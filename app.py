import os
import re
import sqlite3
import json
import tempfile
import time
from datetime import date, datetime
from pathlib import Path
from io import BytesIO
from flask import Flask, g, jsonify, render_template, request, send_file

try:
    from google import genai
except ImportError:
    genai = None

BASE = Path(__file__).parent
DB_PATH = os.environ.get("DATABASE_PATH", str(BASE / "data" / "bolodukaan.db"))

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False

def db():
    if "db" not in g:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection: connection.close()

def rows(sql, values=()):
    return [dict(r) for r in db().execute(sql, values).fetchall()]

def one(sql, values=()):
    row = db().execute(sql, values).fetchone()
    return dict(row) if row else None

def init_db():
    connection = db()
    connection.executescript("""
    CREATE TABLE IF NOT EXISTS products (
      id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
      price REAL NOT NULL CHECK(price >= 0), stock REAL NOT NULL DEFAULT 0 CHECK(stock >= 0), unit TEXT DEFAULT 'pcs');
    CREATE TABLE IF NOT EXISTS customers (
      id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL, balance REAL NOT NULL DEFAULT 0 CHECK(balance >= 0));
    CREATE TABLE IF NOT EXISTS transactions (
      id INTEGER PRIMARY KEY, type TEXT NOT NULL, amount REAL NOT NULL, note TEXT,
      customer_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(customer_id) REFERENCES customers(id));
    CREATE TABLE IF NOT EXISTS sale_items (
      id INTEGER PRIMARY KEY, transaction_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
      quantity REAL NOT NULL, price REAL NOT NULL,
      FOREIGN KEY(transaction_id) REFERENCES transactions(id), FOREIGN KEY(product_id) REFERENCES products(id));
    """)
    if not one("SELECT id FROM products LIMIT 1"):
        connection.executemany("INSERT INTO products(name,price,stock,unit) VALUES(?,?,?,?)", [
            ("rice", 60, 30, "kg"), ("oil", 180, 12, "litre"), ("tea", 10, 80, "packet"), ("milk", 30, 24, "packet")])
    if not one("SELECT id FROM products WHERE name='biscuit'"):
        connection.execute("INSERT INTO products(name,price,stock,unit) VALUES(?,?,?,?)", ("biscuit", 10, 60, "packet"))
    connection.commit()

def money(value): return round(float(value), 2)
def number(text):
    match = re.search(r"(?:₹|rs\.?|rupees?\s*)?(\d+(?:\.\d+)?)", text, re.I)
    return money(match.group(1)) if match else None
def clean(text):
    return re.sub(r"\s+", " ", text.lower().replace("₹", " rs ").strip())
def customer_for(name, create=True):
    if not name: return None
    # Strip possessive suffixes and filler words that sometimes leak in from speech
    name = re.sub(r"['’]s\b", "", str(name), flags=re.I)
    name = re.sub(r"\b(account|today|udhaar|credit|paid|payment|has|have|had)\b", "", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" .,")
    if not name: return None
    # Exact match first (COLLATE NOCASE on column handles case)
    person = one("SELECT * FROM customers WHERE TRIM(name) = TRIM(?)", (name,))
    if not person:
        # Fuzzy fallback: case-insensitive via LOWER(), ignore extra spaces
        person = one("SELECT * FROM customers WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (name,))
    if not person:
        # Partial match: stored name contains input (e.g. "Adil" -> "Adil Kumar")
        like_name = f"%{name}%"
        person = one("SELECT * FROM customers WHERE LOWER(TRIM(name)) LIKE LOWER(TRIM(?))", (like_name,))
    if not person:
        # Reverse whole-word match: input contains stored name (e.g. "Adil Kumar" -> "Adil")
        lowered = name.lower()
        for c in rows("SELECT * FROM customers ORDER BY LENGTH(name) DESC"):
            cname = (c["name"] or "").strip().lower()
            if cname and re.search(rf"\b{re.escape(cname)}\b", lowered):
                person = c
                break
    if not person and create:
        db().execute("INSERT INTO customers(name) VALUES(?)", (name,)); db().commit()
        person = one("SELECT * FROM customers WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (name,))
    return person

def gemini_intent(text):
    """Return a proposed, never-executed transaction from Gemini's structured output."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not genai:
        return None
    catalog = [{"name": p["name"], "price": p["price"], "unit": p["unit"]} for p in rows("SELECT name,price,unit FROM products")]
    known_customers = [c["name"] for c in rows("SELECT name FROM customers ORDER BY name")]
    prompt = f'''You are BoloDukaan's transaction extraction service for an Indian shop. The shopkeeper may speak English, Hindi, Malayalam, Kannada, or code-mixed language. Return ONLY valid JSON, never prose. Do not invent a product, price, customer, or amount. Use null or needs_clarification when uncertain. This is a draft, not permission to save anything. A phrase such as "add 20 kg rice to stock" is stock_add (increase existing stock); "set rice stock to 20" is stock_set (correct the final count). "Adil paid 20" is payment against Adil's existing udhaar, never a product sale. If the spoken customer name matches or transliterates one of the known Customers (e.g. from Malayalam/Hindi), return the exact spelling from Customers.
Catalog: {json.dumps(catalog)}
Customers: {json.dumps(known_customers)}
    Schema: {{"action":"sale|credit|payment|expense|stock_add|stock_set|stock_query|report|unknown","items":[{{"product":"catalog product name or null","quantity":number or null}}],"customer":"string or null","amount":number or null,"label":"string or null","payment_mode":"cash|credit|unknown","product":"catalog product name or null","quantity":number or null,"needs_clarification":["string"],"language":"BCP-47 code"}}
Utterance: {text}'''
    client = gemini_client()
    if not client:
        return None
    preferred = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
    for model in dict.fromkeys([preferred, "gemini-flash-lite-latest", "gemini-3.8-flash"]):
        try:
            response = client.models.generate_content(model=model, contents=prompt)
            draft = json.loads(response.text.strip().removeprefix("```json").removesuffix("```").strip())
            if draft.get("action") in {"sale","credit","payment","expense","stock_add","stock_set","stock_query","report","unknown"}:
                # Payment mode is a financial assertion. Do not let the model infer it
                # from a sentence that did not actually say cash or credit.
                spoken = clean(text)
                cash_words = ("cash", "നഗദ്", "नकद", "ನಗದು")
                credit_words = ("udhaar", "credit", "ഉധാർ", "കടം", "उधार", "ಕಡ")
                # If product line items are present but no credit word was spoken,
                # this is a sale awaiting the shopkeeper's Cash/Udhaar choice.
                if draft.get("action") == "credit" and draft.get("items") and not any(word in spoken for word in credit_words):
                    draft["action"] = "sale"
                if draft.get("action") == "sale":
                    draft["payment_mode"] = "cash" if any(word in spoken for word in cash_words) else "credit" if any(word in spoken for word in credit_words) else "unknown"
                return draft
        except Exception:
            continue
    return None

def intent(text):
    """Deterministic parser. It deliberately returns a draft only; writes occur after explicit confirmation."""
    smart = gemini_intent(text)
    if smart: return smart
    t = clean(text)
    # Familiar multilingual words supplement English item/customer names.
    if any(w in t for w in ("report", "today's sales", "aaj ki bikri", "innu vilpana", "report venam")):
        return {"action":"report"}
    if any(w in t for w in ("stock", "inventory", "ethra stock", "kitna stock", "bacha hai")) and not any(w in t for w in ("add stock", "update stock", "left")):
        product = next((p["name"] for p in rows("SELECT name FROM products") if p["name"].lower() in t), None)
        return {"action":"stock_query", "product":product}
    amount = number(t)
    if any(w in t for w in ("expense", "kharcha", "chilavu", "expense record")):
        # Preserve the category regardless of whether the amount comes before or after
        # the word "expense" (for example, "Record ₹500 electricity expense").
        label = re.sub(r"\b(record|add|an?|expense|kharcha|chilavu|of|as|rs|rupees?)\b", "", t)
        label = re.sub(r"\d+(?:\.\d+)?", "", label).strip(" .,") or "general"
        return {"action":"expense", "amount":amount, "label":label}
    if any(w in t for w in ("paid", "payment", "pay kiya", "koduthu", "adachu")):
        name = re.split(r"\b(?:paid|payment|pay kiya|koduthu|adachu)\b", t)[0].strip()
        name = re.sub(r"\b(?:has|have|had|is|ne|ko|ka|ki)\b$", "", name).strip()
        return {"action":"payment", "customer":name.title(), "amount":amount}
    if any(w in t for w in ("udhaar", "credit", "kadam", "kadham")):
        # accepts: "add 350 udhaar to Sameer" or "Sameer credit 350"
        after = re.split(r"\b(?:to|for)\b", t)[-1] if re.search(r"\b(?:to|for)\b", t) else ""
        before = re.split(r"\b(?:udhaar|credit|kadam|kadham)\b", t)[0]
        name = after or re.sub(r"\b(add|rs|rupees?|\d+(?:\.\d+)?)\b", "", before).strip()
        return {"action":"credit", "customer":name.title(), "amount":amount}
    if any(w in t for w in ("add stock", "update stock", "left", "set stock", "stock is")):
        product = next((p["name"] for p in rows("SELECT name FROM products") if p["name"].lower() in t), None)
        return {"action":"stock_set", "product":product, "quantity":amount}
    if any(w in t for w in ("sell", "sale", "bought", "becha", "vittu")):
        product = next((p for p in rows("SELECT * FROM products") if p["name"].lower() in t), None)
        quantity_match = re.search(r"(?:sell|sale|bought|becha|vittu)\s+(\d+(?:\.\d+)?)", t)
        quantity = money(quantity_match.group(1)) if quantity_match else 1
        return {"action":"sale", "product":product["name"] if product else None, "quantity":quantity}
    return {"action":"unknown"}

def _fmt_qty(val):
    if val is None: return ""
    f = float(val)
    return str(int(f)) if f.is_integer() else f"{f:g}"

def _fmt_rupees(val):
    if val is None: return ""
    f = float(val)
    return str(int(f)) if f.is_integer() else f"{f:.2f}"

def describe(draft):
    action = draft["action"]
    if action == "report": return "Showing today's report."
    if action == "stock_query": return f"Checking stock for {draft['product']}." if draft.get("product") else "Checking all stock."
    if action == "expense": return f"Record ₹{_fmt_rupees(draft.get('amount'))} for {draft.get('label')}. Confirm?"
    if action == "credit": return f"Add ₹{_fmt_rupees(draft.get('amount'))} udhaar for {draft.get('customer')}. Confirm?"
    if action == "payment": return f"Record ₹{_fmt_rupees(draft.get('amount'))} paid by {draft.get('customer')}. Confirm?"
    if action == "stock_add":
        product = one("SELECT unit FROM products WHERE name=?", (draft.get("product"),))
        unit = f" {product['unit']}" if product else ""
        return f"Add {_fmt_qty(draft.get('quantity'))}{unit} {draft.get('product')} to stock. Confirm?"
    if action == "stock_set":
        product = one("SELECT unit FROM products WHERE name=?", (draft.get("product"),))
        unit = f" {product['unit']}" if product else ""
        return f"Set {draft.get('product')} stock to {_fmt_qty(draft.get('quantity'))}{unit}. Confirm?"
    if action == "sale":
        items = draft.get("items") or [{"product":draft.get("product"), "quantity":draft.get("quantity")}]
        lines, total = [], 0
        for item in items:
            product = one("SELECT * FROM products WHERE name=?", (item.get("product"),))
            if not product or not item.get("quantity"): continue
            line_total = money(product["price"] * float(item["quantity"]))
            total += line_total
            lines.append(f"{_fmt_qty(item['quantity'])} {product['unit']} {product['name']}")
        line = ", ".join(lines) or ", ".join(f"{i.get('quantity')} {i.get('product')}" for i in items)
        extra = draft.get("needs_clarification") or []
        if extra: return extra[0]
        payment = draft.get("payment_mode", "unknown")
        if payment == "unknown":
            return f"{line}, total ₹{_fmt_rupees(total)}. Cash or udhaar?"
        return f"{line}, ₹{_fmt_rupees(total)} ({payment}). Confirm?"
    return "I didn't catch that. Please say it again."

def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def valid(d):
    if not isinstance(d, dict) or not d.get("action"):
        return "I could not recognize a supported command."
    action = d["action"]
    if action in ("report", "stock_query"): return None
    if action == "unknown": return "I could not recognize a supported command."
    if action in ("expense", "credit", "payment"):
        amount = _as_float(d.get("amount"))
        if amount is None or amount <= 0:
            return "Please include a positive amount."
    if action in ("credit", "payment") and not d.get("customer"): return "Please include the customer name."
    if action in ("stock_add", "stock_set"):
        quantity = _as_float(d.get("quantity"))
        if not d.get("product") or quantity is None or quantity < 0:
            return "Say a known product and a non-negative stock quantity."
    if action == "sale":
        items = d.get("items") or [{"product":d.get("product"), "quantity":d.get("quantity")}]
        if not items:
            return "Please name a catalogue product and a positive quantity for every item."
        for i in items:
            qty = _as_float(i.get("quantity")) if isinstance(i, dict) else None
            if not isinstance(i, dict) or not i.get("product") or qty is None or qty <= 0:
                return "Please name a catalogue product and a positive quantity for every item."
        if d.get("needs_clarification"): return d["needs_clarification"][0]
        if d.get("payment_mode") == "credit" and not d.get("customer"): return "Please say which customer's udhaar to add this bill to."
    if action not in ("expense", "credit", "payment", "stock_add", "stock_set", "sale"):
        return "I could not recognize a supported command."

def execute(d):
    error = valid(d)
    if error: return {"ok":False, "message":error}
    action = d["action"]; connection = db()
    if action == "report": return {"ok":True, "message":"Report ready.", "report":report()}
    if action == "stock_query":
        product = one("SELECT * FROM products WHERE name=?", (d["product"],)) if d.get("product") else None
        return {"ok":True, "message": f"{product['name'].title()} has {product['stock']} {product['unit']}." if product else "Stock list ready.", "inventory": [product] if product else rows("SELECT * FROM products ORDER BY name")}
    if action == "expense":
        amount = money(d["amount"])
        connection.execute("INSERT INTO transactions(type,amount,note) VALUES('expense',?,?)", (amount, d["label"])); connection.commit()
        return {"ok":True,"message":f"Expense of ₹{amount:.2f} for {d['label']} recorded."}
    if action in ("credit", "payment"):
        amount = money(d["amount"])
        customer = customer_for(d["customer"], create=(action == "credit"))
        if not customer:
            return {"ok":False,"message":f"{d['customer']} has no outstanding udhaar balance."}
        if action == "payment" and amount > customer["balance"]:
            return {"ok":False,"message":f"Payment exceeds {customer['name']}'s outstanding balance of ₹{customer['balance']:.2f}."}
        delta = amount if action == "credit" else -amount
        connection.execute("UPDATE customers SET balance=balance+? WHERE id=?", (delta, customer["id"]))
        connection.execute("INSERT INTO transactions(type,amount,note,customer_id) VALUES(?,?,?,?)", (action,amount,"Voice confirmed",customer["id"]))
        connection.commit(); updated=one("SELECT * FROM customers WHERE id=?",(customer["id"],))
        return {"ok":True,"message":f"{action.title()} saved. {updated['name']} balance is ₹{updated['balance']:.2f}."}
    if action in ("stock_add", "stock_set"):
        quantity = money(d["quantity"])
        if action == "stock_add":
            connection.execute("UPDATE products SET stock=stock+? WHERE name=?", (quantity,d["product"]))
            connection.commit(); product = one("SELECT * FROM products WHERE name=?", (d["product"],))
            return {"ok":True,"message":f"Added {quantity} {product['unit']} {product['name']}. New stock is {product['stock']} {product['unit']}."}
        connection.execute("UPDATE products SET stock=? WHERE name=?", (quantity,d["product"])); connection.commit()
        return {"ok":True,"message":f"{d['product'].title()} stock set to {quantity}."}
    items = d.get("items") or [{"product":d["product"], "quantity":d["quantity"]}]
    resolved, requested_by_id = [], {}
    for item in items:
        product=one("SELECT * FROM products WHERE name=?",(item["product"],))
        quantity=money(item["quantity"])
        if not product: return {"ok":False,"message":f"{item['product']} is not in the catalogue yet."}
        new_total_qty = money(requested_by_id.get(product["id"], 0) + quantity)
        if new_total_qty > product["stock"]: return {"ok":False,"message":f"Only {product['stock']} {product['unit']} of {product['name']} is in stock."}
        requested_by_id[product["id"]] = new_total_qty
        resolved.append((product,quantity))
    total=money(sum(product["price"]*quantity for product,quantity in resolved))
    note=", ".join(f"{quantity} {product['name']}" for product,quantity in resolved)
    customer = customer_for(d["customer"], True) if d.get("payment_mode") == "credit" else None
    cursor=connection.execute("INSERT INTO transactions(type,amount,note,customer_id) VALUES('sale',?,?,?)",(total,note,customer["id"] if customer else None))
    for product,quantity in resolved:
        connection.execute("INSERT INTO sale_items(transaction_id,product_id,quantity,price) VALUES(?,?,?,?)",(cursor.lastrowid,product["id"],quantity,product["price"]))
        connection.execute("UPDATE products SET stock=stock-? WHERE id=?",(quantity,product["id"]))
    if customer:
        connection.execute("UPDATE customers SET balance=balance+? WHERE id=?", (total, customer["id"]))
    connection.commit()
    return {"ok":True,"message":f"Udhaar sale recorded for {customer['name']}: ₹{total:.2f}. Stock updated. Outstanding balance is ₹{customer['balance'] + total:.2f}." if customer else f"Cash sale recorded for ₹{total:.2f}. Stock updated."}

def report():
    today=date.today().isoformat()
    sales=one("SELECT COALESCE(SUM(amount),0) total FROM transactions WHERE type='sale' AND date(created_at)=?",(today,))["total"]
    expenses=one("SELECT COALESCE(SUM(amount),0) total FROM transactions WHERE type='expense' AND date(created_at)=?",(today,))["total"]
    pending=one("SELECT COALESCE(SUM(balance),0) total FROM customers")["total"]
    return {"sales":money(sales),"expenses":money(expenses),"net":money(sales-expenses),"pending_credit":money(pending),"low_stock":rows("SELECT name,stock,unit FROM products WHERE stock <= 5 ORDER BY stock")}

def gemini_client():
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not genai:
        return None
    try:
        from google.genai import types
        return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=12000))
    except Exception:
        return genai.Client(api_key=key)

@app.route("/")
def home(): return render_template("index.html")
@app.route("/api/dashboard")
def dashboard(): return jsonify({"report":report(),"products":rows("SELECT * FROM products ORDER BY name"),"customers":rows("SELECT * FROM customers ORDER BY balance DESC"),"transactions":rows("SELECT t.*,c.name customer FROM transactions t LEFT JOIN customers c ON c.id=t.customer_id ORDER BY t.id DESC LIMIT 12")})
@app.route("/api/interpret", methods=["POST"])
def interpret():
    text=request.json.get("text", "") if request.is_json else ""
    draft=intent(text); return jsonify({"draft":draft,"message":describe(draft),"error":valid(draft)})
@app.route("/api/confirm", methods=["POST"])
def confirm(): return jsonify(execute(request.json.get("draft", {})))

def _normalize_audio_mime(mimetype, suffix):
    base = (mimetype or "").split(";")[0].strip().lower()
    if base and base != "application/octet-stream":
        return base
    return {
        ".webm": "audio/webm",
        ".mp4": "audio/mp4",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".oga": "audio/ogg",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
    }.get((suffix or "").lower(), "audio/webm")

@app.route("/api/transcribe", methods=["POST"])
def transcribe():
    """Transcribe a short shop command recorded in the browser microphone."""
    client, audio = gemini_client(), request.files.get("audio")
    if not client: return jsonify({"ok":False,"message":"Voice intelligence is not configured. Use the typed fallback."}), 503
    if not audio or not audio.filename: return jsonify({"ok":False,"message":"No recording was received."}), 400
    audio_bytes = audio.read()
    if not audio_bytes:
        return jsonify({"ok":False,"message":"The recording was empty. Tap the mic, speak clearly, then tap again to stop."}), 400
    suffix = Path(audio.filename).suffix or ".webm"
    mime_type = _normalize_audio_mime(audio.mimetype, suffix)
    # Language hint from client — improves multilingual accuracy significantly
    lang_hint = (request.form.get("language") or "").strip()
    lang_map = {
        "ml": "Malayalam", "ml-in": "Malayalam",
        "hi": "Hindi",     "hi-in": "Hindi",
        "kn": "Kannada",   "kn-in": "Kannada",
        "ta": "Tamil",     "ta-in": "Tamil",
        "te": "Telugu",    "te-in": "Telugu",
        "mr": "Marathi",   "mr-in": "Marathi",
        "gu": "Gujarati",  "gu-in": "Gujarati",
        "en": "English",   "en-in": "English",
    }
    lang_name = lang_map.get((lang_hint or "en").lower(), "")
    if lang_name and lang_name != "English":
        lang_instruction = f"The shopkeeper is speaking in {lang_name}. "
    else:
        lang_instruction = ""
    instruction = (
        f"{lang_instruction}Transcribe this short Indian shopkeeper command verbatim. "
        "Preserve product names, numbers, currency amounts, and the exact spoken language. "
        "Return only the transcript text, nothing else."
    )
    # Try dedicated transcription model first, then fast flash models as fallback
    preferred = os.environ.get("GEMINI_TRANSCRIBE_MODEL", "gemini-3.5-transcribe")
    fallback_models = ["gemini-flash-lite-latest", "gemini-3.8-flash"]
    models_to_try = list(dict.fromkeys([preferred] + fallback_models))
    path = None
    try:
        from google.genai import types
        all_errors = True  # True until at least one model returns (even empty)
        for model in models_to_try:
            try:
                if len(audio_bytes) <= 10 * 1024 * 1024:
                    content_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
                    result = client.models.generate_content(model=model, contents=[content_part, instruction])
                else:
                    if not path:
                        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
                            path = temp.name; temp.write(audio_bytes)
                    uploaded = client.files.upload(file=path, config=types.UploadFileConfig(mimeType=mime_type))
                    for _ in range(12):
                        uploaded = client.files.get(name=uploaded.name)
                        state = getattr(uploaded.state, "name", str(uploaded.state))
                        if state == "ACTIVE": break
                        if state == "FAILED": raise RuntimeError("audio processing failed")
                        time.sleep(1)
                    else: raise RuntimeError("audio processing timed out")
                    result = client.models.generate_content(model=model, contents=[uploaded, instruction])
                    try: client.files.delete(name=uploaded.name)
                    except Exception: pass
                all_errors = False  # model responded (even if empty)
                transcript = (getattr(result, "text", None) or "").strip()
                if transcript:
                    return jsonify({"ok":True,"transcript":transcript})
                app.logger.warning("Empty transcript from %s, trying next model", model)
            except Exception as error:
                app.logger.warning("Transcription failed (%s): %s", model, type(error).__name__)
                continue
        if all_errors:
            return jsonify({"ok":False,"message":"I could not transcribe that recording. Please try again or type it."}), 502
        return jsonify({"ok":False,"message":"I could not hear any speech in that recording. Please speak closer to the mic and try again."}), 422
    except Exception as error:
        app.logger.warning("Voice transcription outer error: %s", type(error).__name__)
        return jsonify({"ok":False,"message":"I could not transcribe that recording. Please try again or type it."}), 502
    finally:
        if path:
            try: os.unlink(path)
            except OSError: pass

LANG_NAMES = {
    "ml": "Malayalam", "ml-in": "Malayalam",
    "hi": "Hindi",     "hi-in": "Hindi",
    "kn": "Kannada",   "kn-in": "Kannada",
    "ta": "Tamil",     "ta-in": "Tamil",
    "te": "Telugu",    "te-in": "Telugu",
    "mr": "Marathi",   "mr-in": "Marathi",
    "gu": "Gujarati",  "gu-in": "Gujarati",
}

def _translate_for_speech(client, text, language):
    """Translate English app reply into the target language using a text model.
    Returns the translated string, or the original text if translation fails."""
    lang_name = LANG_NAMES.get((language or "").lower())
    if not lang_name or not client:
        return text
    prompt = (
        f"Translate this short shopkeeper app reply into {lang_name}. "
        f"Keep product names, numbers, and rupee amounts as-is. "
        f"Return only the translated sentence, nothing else.\n\n{text}"
    )
    preferred = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
    for model in dict.fromkeys([preferred, "gemini-flash-lite-latest", "gemini-3.8-flash"]):
        try:
            result = client.models.generate_content(model=model, contents=prompt)
            translated = (getattr(result, "text", None) or "").strip()
            if translated:
                return translated
        except Exception as err:
            app.logger.warning("Translation failed (%s): %s", model, err)
    return text

def _gtts_speak(text, language):
    """Fallback TTS using gTTS (no API quota). Returns BytesIO MP3 or raises."""
    try:
        from gtts import gTTS
    except ImportError:
        raise RuntimeError("gTTS not installed")
    lang_map = {
        "en": "en", "hi": "hi", "ml": "ml", "kn": "kn",
        "ta": "ta", "te": "te", "mr": "mr", "gu": "gu",
    }
    tld_map = {"en-IN": "co.in", "en-GB": "co.uk", "en-AU": "com.au"}
    lang_code = lang_map.get((language or "en").split("-")[0].lower(), "en")
    tld = tld_map.get(language, "com")
    buf = BytesIO()
    gTTS(text=text, lang=lang_code, tld=tld, slow=False).write_to_fp(buf)
    buf.seek(0)
    return buf

@app.route("/api/speak", methods=["POST"])
def speak():
    """Generate server-side speech. Translates first, then uses Gemini TTS or gTTS."""
    client = gemini_client()
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text", "")).strip()[:600]
    if not text: return jsonify({"ok": False}), 400
    language = payload.get("language", "en-IN")

    # ── Translate to target language first (clean text, no instructions) ──
    is_english = str(language).lower().startswith("en")
    speak_text = text if is_english else _translate_for_speech(client, text, language)

    # ── Gemini TTS (best quality) — just speak the text, no prompt mixing ──
    if client:
        from google.genai import types
        preferred = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        models = list(dict.fromkeys([preferred, "gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts"]))
        for model in models:
            try:
                result = client.models.generate_content(
                    model=model, contents=speak_text,
                    config=types.GenerateContentConfig(
                        responseModalities=["AUDIO"],
                        speechConfig=types.SpeechConfig(
                            voiceConfig=types.VoiceConfig(
                                prebuiltVoiceConfig=types.PrebuiltVoiceConfig(voiceName="Kore")),
                            languageCode=language)))
                candidates = getattr(result, "candidates", None) or []
                parts = getattr(getattr(candidates[0], "content", None), "parts", None) or [] if candidates else []
                audio = next((part.inline_data for part in parts if getattr(part, "inline_data", None)), None)
                if not audio or not getattr(audio, "data", None):
                    raise ValueError("no audio in response")
                return send_file(BytesIO(audio.data), mimetype=audio.mime_type or "audio/wav",
                                 download_name="bolodukaan-reply.wav")
            except Exception as error:
                app.logger.warning("Voice synthesis failed (%s): %s", model, type(error).__name__)

    # ── gTTS fallback (free, no quota, always available) ──────────────
    try:
        mp3_buf = _gtts_speak(speak_text, language)
        return send_file(mp3_buf, mimetype="audio/mpeg", download_name="bolodukaan-reply.mp3")
    except Exception as err:
        app.logger.warning("gTTS fallback failed: %s", err)
        return jsonify({"ok": False, "message": "Speech unavailable — please read the reply on screen."}), 503


with app.app_context(): init_db()
if __name__ == "__main__": app.run(host="0.0.0.0", port=int(os.environ.get("PORT",5000)))
