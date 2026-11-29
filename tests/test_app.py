import io, os, tempfile, unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
import app as bolodukaan_app
from app import app


class _FakeModels:
    def __init__(self, text=None, error=None):
        self._text = text
        self._error = error
        self.calls = []

    def generate_content(self, model, contents):
        self.calls.append((model, contents))
        if self._error:
            raise self._error
        return SimpleNamespace(text=self._text)


class _FakeClient:
    def __init__(self, text=None, error=None):
        self.models = _FakeModels(text=text, error=error)


class BoloDukaanTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def review(self, text):
        return self.client.post('/api/interpret', json={'text': text}).get_json()['draft']

    def confirm(self, draft):
        return self.client.post('/api/confirm', json={'draft': draft}).get_json()

    def test_sale_changes_stock_only_after_confirmation(self):
        inventory = self.client.get('/api/dashboard').get_json()['products']
        before = next(p['stock'] for p in inventory if p['name'] == 'rice')
        draft = self.review('sell 2 rice')
        self.assertEqual(draft['action'], 'sale')
        inventory = self.client.get('/api/dashboard').get_json()['products']
        self.assertEqual(next(p['stock'] for p in inventory if p['name'] == 'rice'), before)
        self.assertTrue(self.confirm(draft)['ok'])
        inventory = self.client.get('/api/dashboard').get_json()['products']
        self.assertEqual(next(p['stock'] for p in inventory if p['name'] == 'rice'), before - 2)

    def test_interpret_never_writes_any_command_type(self):
        before_dash = self.client.get('/api/dashboard').get_json()
        for cmd in [
            'Add ₹120 udhaar to Riya',
            'Record ₹90 tea expense',
            'Add 10 kg rice to stock',
            'unknown gibberish xyz',
        ]:
            self.review(cmd)
        after_dash = self.client.get('/api/dashboard').get_json()
        self.assertEqual(len(before_dash['transactions']), len(after_dash['transactions']))
        self.assertEqual(before_dash['products'], after_dash['products'])
        self.assertEqual(before_dash['customers'], after_dash['customers'])

    def test_credit_and_partial_payment(self):
        self.assertTrue(self.confirm(self.review('Add ₹350 udhaar to Sameer'))['ok'])
        result = self.confirm(self.review('Sameer paid ₹200'))
        self.assertTrue(result['ok'])
        self.assertIn('₹150.00', result['message'])

    def test_prevents_overpayment_and_phantom_customer_creation(self):
        before_customers = {c['name'] for c in self.client.get('/api/dashboard').get_json()['customers']}
        result = self.confirm(self.review('GhostCustomer paid ₹200'))
        self.assertFalse(result['ok'])
        after_customers = {c['name'] for c in self.client.get('/api/dashboard').get_json()['customers']}
        self.assertEqual(before_customers, after_customers)

    def test_prevents_negative_stock_and_duplicate_line_overflow(self):
        self.assertFalse(self.confirm(self.review('sell 999 rice'))['ok'])
        before = {p['name']: p['stock'] for p in self.client.get('/api/dashboard').get_json()['products']}
        # First item is valid, second exceeds stock -> neither must change.
        res_atomic = self.confirm({
            'action': 'sale',
            'items': [{'product': 'milk', 'quantity': 1}, {'product': 'rice', 'quantity': 999}],
        })
        self.assertFalse(res_atomic['ok'])
        # Duplicate items summing past available stock must be rejected atomically.
        half_plus = before['rice']
        res_dup = self.confirm({
            'action': 'sale',
            'items': [{'product': 'rice', 'quantity': half_plus}, {'product': 'rice', 'quantity': 1}],
        })
        self.assertFalse(res_dup['ok'])
        after = {p['name']: p['stock'] for p in self.client.get('/api/dashboard').get_json()['products']}
        self.assertEqual(before, after)

    def test_rejects_invalid_amounts_quantities_and_missing_credit_customer(self):
        self.assertFalse(self.confirm({'action': 'expense', 'amount': 0, 'label': 'tea'})['ok'])
        self.assertFalse(self.confirm({'action': 'expense', 'amount': -50, 'label': 'tea'})['ok'])
        self.assertFalse(self.confirm({'action': 'credit', 'customer': 'Adil', 'amount': 'abc'})['ok'])
        self.assertFalse(self.confirm({'action': 'stock_set', 'product': 'rice', 'quantity': -1})['ok'])
        self.assertFalse(self.confirm({'action': 'sale', 'product': 'rice', 'quantity': 1, 'payment_mode': 'credit'})['ok'])
        self.assertFalse(self.confirm({'action': 'unknown'})['ok'])

    def test_expense_and_report(self):
        expense = self.confirm(self.review('Record ₹500 electricity expense'))
        self.assertTrue(expense['ok'])
        self.assertIn('electricity', expense['message'])
        report = self.confirm(self.review('show report'))
        self.assertGreaterEqual(report['report']['expenses'], 500.0)
        self.assertEqual(
            report['report']['net'],
            round(report['report']['sales'] - report['report']['expenses'], 2),
        )

    def test_multi_item_sale_is_atomic(self):
        before = {p['name']: p['stock'] for p in self.client.get('/api/dashboard').get_json()['products']}
        result = self.confirm({'action': 'sale', 'items': [{'product': 'milk', 'quantity': 2}, {'product': 'biscuit', 'quantity': 3}]})
        self.assertTrue(result['ok'])
        after = {p['name']: p['stock'] for p in self.client.get('/api/dashboard').get_json()['products']}
        self.assertEqual(after['milk'], before['milk'] - 2)
        self.assertEqual(after['biscuit'], before['biscuit'] - 3)

    def test_udhaar_sale_payment_and_stock_add(self):
        sale = {'action': 'sale', 'items': [{'product': 'biscuit', 'quantity': 2}], 'customer': 'Adil', 'payment_mode': 'credit'}
        self.assertIn('Udhaar sale recorded', self.confirm(sale)['message'])
        self.assertIn('₹0.00', self.confirm({'action': 'payment', 'customer': 'Adil', 'amount': 20})['message'])
        before = next(p['stock'] for p in self.client.get('/api/dashboard').get_json()['products'] if p['name'] == 'rice')
        self.assertTrue(self.confirm({'action': 'stock_add', 'product': 'rice', 'quantity': 20})['ok'])
        after = next(p['stock'] for p in self.client.get('/api/dashboard').get_json()['products'] if p['name'] == 'rice')
        self.assertEqual(after, before + 20)

    def test_transcribe_requires_key_and_non_empty_audio(self):
        with patch.object(bolodukaan_app, 'gemini_client', return_value=None):
            res = self.client.post('/api/transcribe')
            self.assertEqual(res.status_code, 503)
            self.assertFalse(res.get_json()['ok'])

        fake = _FakeClient(text='sell 2 rice')
        with patch.object(bolodukaan_app, 'gemini_client', return_value=fake):
            res_missing = self.client.post('/api/transcribe')
            self.assertEqual(res_missing.status_code, 400)

            res_empty = self.client.post(
                '/api/transcribe',
                data={'audio': (io.BytesIO(b''), 'shop-command.webm', 'audio/webm;codecs=opus')},
                content_type='multipart/form-data',
            )
            self.assertEqual(res_empty.status_code, 400)
            self.assertEqual(len(fake.models.calls), 0)

    def test_transcribe_webm_opus_success_empty_transcript_and_upstream_error(self):
        fake_ok = _FakeClient(text='  sell 2 rice  ')
        with patch.object(bolodukaan_app, 'gemini_client', return_value=fake_ok):
            res = self.client.post(
                '/api/transcribe',
                data={'audio': (io.BytesIO(b'WEBM_BYTES'), 'shop-command.webm', 'audio/webm;codecs=opus')},
                content_type='multipart/form-data',
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json(), {'ok': True, 'transcript': 'sell 2 rice'})
            _, contents = fake_ok.models.calls[0]
            self.assertEqual(contents[0].inline_data.mime_type, 'audio/webm')

        fake_none = _FakeClient(text=None)
        with patch.object(bolodukaan_app, 'gemini_client', return_value=fake_none):
            res = self.client.post(
                '/api/transcribe',
                data={'audio': (io.BytesIO(b'WEBM_BYTES'), 'shop-command.webm', 'audio/webm')},
                content_type='multipart/form-data',
            )
            self.assertEqual(res.status_code, 422)
            self.assertFalse(res.get_json()['ok'])

        fake_err = _FakeClient(error=RuntimeError('upstream failure'))
        with patch.object(bolodukaan_app, 'gemini_client', return_value=fake_err):
            res = self.client.post(
                '/api/transcribe',
                data={'audio': (io.BytesIO(b'WEBM_BYTES'), 'shop-command.webm', 'audio/webm')},
                content_type='multipart/form-data',
            )
            self.assertEqual(res.status_code, 502)
            self.assertFalse(res.get_json()['ok'])

    def test_payment_matches_customer_with_filler_words_and_case(self):
        self.client.post('/api/confirm', json={'draft': {'action': 'credit', 'customer': 'Kiran', 'amount': 150}})
        with patch.object(bolodukaan_app, 'gemini_intent', return_value=None):
            draft = self.client.post('/api/interpret', json={'text': 'Kiran has paid 100 rupees'}).get_json()['draft']
            self.assertEqual(draft['action'], 'payment')
            self.assertEqual(draft['customer'], 'Kiran')
        res = self.client.post('/api/confirm', json={'draft': {'action': 'payment', 'customer': "Kiran's", 'amount': 100}}).get_json()
        self.assertTrue(res['ok'])
        self.assertIn('50.00', res['message'])


if __name__ == '__main__':
    unittest.main()
