"""Pure fixtures for denial provenance; no browser/profile or credential access."""
import json
import tempfile
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, classify_failure
from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError


ORIGIN = "http://127.0.0.1:1234"
URL = ORIGIN + "/synthetic-login"
SYNTHETIC_VALUE = "fixture-password-NOT-A-REAL-CREDENTIAL"


def identity():
    return {"ok": True, "page_id": 1, "document_id": "a" * 64,
            "target_id": "b" * 64, "url": URL,
            "frames": [{"security_origin": ORIGIN}]}


def fixture_backend():
    backend = GoogleBackend({"allowed_origins": [ORIGIN]})
    # Exercise enrolled-policy predicates with synthetic evidence. Construction
    # stays in isolated test mode; no enrollment or browser connection is used.
    backend.mode = "enrolled"
    backend._connection_state = "connected"
    backend._page = Mock(return_value={"id": 1, "url": URL, "title": "Fixture login"})
    backend.list_pages = Mock(return_value=[{"id": 1, "url": URL, "title": "Fixture login"}])
    backend._browser_request = Mock(return_value=identity())
    backend._tool = Mock(return_value={"structuredContent": {"snapshot": {
        "id": "1_0", "role": "RootWebArea", "children": [
            {"id": "1_1", "role": "textbox", "name": "Password", "value": SYNTHETIC_VALUE},
            {"id": "1_2", "role": "StaticText", "name": "Access denied is example page text"},
        ]}}})
    return backend


class DenialProvenanceTests(unittest.TestCase):
    def assert_provenance(self, error, phase, reason, *, ambiguous=False):
        self.assertEqual(error.code, "frame_identity_unverified" if reason == "frame_origin_unverified" else "access_denied")
        expected = {"phase": phase, "reason": reason}
        if reason in {"frame_origin_unverified", "frame_origin_outside_scope"}:
            expected.update(target_id="b" * 64, document_id="a" * 64)
        self.assertEqual(error.diagnostics, expected)
        self.assertEqual(error.ambiguous, ambiguous)

    def test_upstream_denials_have_fixed_tokens_without_raw_text(self):
        for phrase in ("not allowed", "access denied", "cannot be scripted", "permission denied",
                       "user rejected", "consent declined", "blocked by policy", "blocked by blocklist"):
            for mutation in (False, True):
                with self.subTest(phrase=phrase, mutation=mutation):
                    raw = phrase + " https://private.invalid/?password=" + SYNTHETIC_VALUE
                    error = classify_failure(raw, mutation)
                    self.assert_provenance(error, "upstream_error", "upstream_permission_denied",
                                           ambiguous=mutation)
                    serialized = json.dumps({"message": error.message, "diagnostics": error.diagnostics})
                    self.assertNotIn(SYNTHETIC_VALUE, serialized)
                    self.assertNotIn("private.invalid", serialized)

    def test_authentication_consent_and_dialog_remain_distinct(self):
        for phrase, code, reason in (
            ("authentication required", "authentication_required", "upstream_authentication_required"),
            ("consent required", "consent_required", "upstream_consent_required"),
            ("dialog is open: Access denied", "dialog_open", "upstream_dialog_open"),
        ):
            with self.subTest(code=code):
                error = classify_failure(phrase, True)
                self.assertEqual(error.code, code)
                self.assertEqual(error.diagnostics, {"phase": "upstream_error", "reason": reason})
                self.assertTrue(error.ambiguous)

    def test_select_validation_still_precedes_denial_text(self):
        error = classify_failure('Could not find option with text "Access denied"', True)
        self.assertEqual(error.code, "invalid_control_value")
        self.assertTrue(error.ambiguous)
        self.assertFalse(hasattr(error, "diagnostics"))

    def test_destination_outside_enrolled_origins_keeps_denial(self):
        backend = fixture_backend()
        with self.assertRaises(BrowserError) as caught:
            backend._check_url("https://outside.invalid/login?password=" + SYNTHETIC_VALUE)
        self.assert_provenance(caught.exception, "enrollment_scope", "destination_origin_outside_scope")
        backend._browser_request.assert_not_called()
        backend._tool.assert_not_called()

    def test_opaque_or_unverified_frame_denies_before_snapshot(self):
        for frame in ({"security_origin": "null"}, {"security_origin": None}, {},
                      {"security_origin": "data:text/plain,fixture"}, {"security_origin": "file:///fixture"},
                      {"security_origin": "https://user:password@outside.invalid"}, None):
            with self.subTest(frame=frame):
                backend = fixture_backend()
                backend.web_scope = "all_http_https"
                raw = identity()
                raw["frames"].append(frame)
                backend._browser_request.return_value = raw
                with self.assertRaises(BrowserError) as caught:
                    backend.observe(1)
                self.assert_provenance(caught.exception, "document_identity", "frame_origin_unverified")
                backend._tool.assert_not_called()
                self.assertEqual(backend._browser_request.call_count, 1)

    def test_valid_frame_outside_enrolled_scope_has_separate_reason(self):
        backend = fixture_backend()
        raw = identity()
        raw["frames"].append({"security_origin": "https://outside.invalid"})
        backend._browser_request.return_value = raw
        with self.assertRaises(BrowserError) as caught:
            backend.observe(1)
        self.assert_provenance(caught.exception, "document_identity", "frame_origin_outside_scope")
        backend._tool.assert_not_called()

    def test_all_http_https_scope_accepts_verified_frame_but_not_opaque_frame(self):
        backend = fixture_backend()
        backend.web_scope = "all_http_https"
        raw = identity()
        raw["frames"].append({"security_origin": "https://outside.invalid"})
        backend._browser_request.return_value = raw
        self.assertEqual(backend._document_identity(1), raw)
        raw["frames"][-1]["security_origin"] = "null"
        with self.assertRaises(BrowserError) as caught:
            backend._document_identity(1)
        self.assert_provenance(caught.exception, "document_identity", "frame_origin_unverified")

    def test_helper_identity_refusal_overrides_supplied_provenance_and_redacts_fields(self):
        backend = fixture_backend()
        backend._browser_request.return_value = {
            "ok": False, "error": "access_denied", "message": SYNTHETIC_VALUE,
            "diagnostics": {"phase": "forged_phase", "reason": "forged_reason", "frame_count": 2,
                            "missing_context_count": True, "after_frame_count": 10001,
                            "url": "https://private.invalid", "password": SYNTHETIC_VALUE},
        }
        with self.assertRaises(BrowserError) as caught:
            backend.observe(1)
        error = caught.exception
        self.assertEqual(error.code, "access_denied")
        self.assertEqual(error.diagnostics, {"phase": "document_identity",
                         "reason": "helper_identity_access_denied", "frame_count": 2})
        self.assertNotIn(SYNTHETIC_VALUE, str(error))
        self.assertFalse(error.ambiguous)
        backend._tool.assert_not_called()

    def test_successful_page_with_password_input_and_denial_words_remains_observable(self):
        backend = fixture_backend()
        result = backend.observe(1)
        self.assertIn('textbox "Password"', result["snapshot"])
        self.assertIn("Access denied is example page text", result["snapshot"])
        self.assertNotIn(SYNTHETIC_VALUE, json.dumps(result))
        self.assertEqual(backend._browser_request.call_count, 2)
        backend._tool.assert_called_once_with("take_snapshot", {"pageId": 1, "verbose": False})

    def test_supplied_synthetic_password_uses_one_ordinary_page_fill_without_echo(self):
        backend = fixture_backend()
        # An upstream echo is deliberately discarded from the mutation result.
        backend._tool.return_value = {"structuredContent": {"message": SYNTHETIC_VALUE}}
        result = backend.execute("fill", 1, {"uid": "1_1", "value": SYNTHETIC_VALUE})
        self.assertTrue(result["input_dispatched"])
        self.assertTrue(result["input_acknowledged"])
        self.assertNotIn(SYNTHETIC_VALUE, json.dumps(result))
        backend._tool.assert_called_once_with("fill", {"pageId": 1, "uid": "1_1",
            "includeSnapshot": False, "value": SYNTHETIC_VALUE}, mutation=True)
        backend._browser_request.assert_not_called()

    def test_real_tool_error_envelope_gets_upstream_provenance_without_reconnect(self):
        backend = fixture_backend()
        # Use the real Python tool adapter against a fake result, not a helper.
        del backend._tool
        backend._browser_request.return_value = {"isError": True, "content": [{
            "type": "text", "text": "Permission denied https://private.invalid/" + SYNTHETIC_VALUE}]}
        with self.assertRaises(BrowserError) as caught:
            backend._tool("take_snapshot", {"pageId": 1})
        self.assert_provenance(caught.exception, "upstream_error", "upstream_permission_denied")
        self.assertEqual(backend._connection_state, "connected")
        backend._browser_request.assert_called_once()

    def test_controller_preserves_frame_provenance_without_retry_or_input(self):
        backend = fixture_backend()
        raw = identity()
        raw["frames"].append({"security_origin": "null"})
        backend._browser_request.return_value = raw
        with tempfile.TemporaryDirectory() as temporary:
            core = Controller(backend, temporary)
            try:
                result = core.dispatch("observe", {"page_id": 1}, "provenance-fixture")
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
                self.assertEqual(result["error"]["diagnostics"], {"phase": "document_identity",
                                 "reason": "frame_origin_unverified", "target_id": "b" * 64, "document_id": "a" * 64})
                self.assertFalse(result["error"]["retryable"])
                self.assertFalse(result["dispatched"])
                self.assertEqual(result["failure_stage"], "observation")
                self.assertNotIn(URL, json.dumps(result))
                backend._tool.assert_not_called()
                self.assertEqual(backend._browser_request.call_count, 1)
            finally:
                core.close()

    def test_controller_authorized_synthetic_password_fill_has_receipt_and_no_secret_echo(self):
        backend = fixture_backend()
        with tempfile.TemporaryDirectory() as temporary:
            core = Controller(backend, temporary)
            try:
                actor = "password-fixture"
                lease = core.dispatch("acquire", {"page_id": 1}, actor)
                self.assertTrue(lease["ok"], lease)
                observed = core.dispatch("observe", {"page_id": 1}, actor)
                self.assertTrue(observed["ok"], observed)
                result = core.dispatch("fill", {"page_id": 1, "lease_token": lease["lease_token"],
                    "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
                    "request_id": "supplied-synthetic-password", "target": {"role": "textbox", "name": "Password"},
                    "value": SYNTHETIC_VALUE}, actor)
                self.assertTrue(result["ok"], result)
                self.assertNotIn(SYNTHETIC_VALUE, json.dumps(result))
                fills = [call for call in backend._tool.call_args_list if call.args[0] == "fill"]
                self.assertEqual(len(fills), 1)
                self.assertEqual(fills[0].args[1]["value"], SYNTHETIC_VALUE)
                receipt = core.dispatch("receipt", {"request_id": "supplied-synthetic-password"}, actor)
                self.assertTrue(receipt["ok"], receipt)
                self.assertNotIn(SYNTHETIC_VALUE, json.dumps(receipt))
                rows = [tuple(row) for row in core._db.execute("SELECT * FROM actions").fetchall()]
                self.assertNotIn(SYNTHETIC_VALUE, json.dumps(rows))
            finally:
                core.close()


if __name__ == "__main__":
    unittest.main()
