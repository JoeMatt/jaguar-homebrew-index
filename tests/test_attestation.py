import base64
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import attestation  # noqa: E402
from attestation import AttestationError, sign, sign_raw, verify  # noqa: E402

# Cross-language vector: the same three constants are in workers/patreon-oauth/test/attestation.test.mjs.
VECTOR_SECRET = "test-secret"
VECTOR_PAYLOAD_JSON = (
    '{"v":1,"platform":"patreon","account":"example-dev","userId":"12345","campaignId":"67890",'
    '"campaignURL":"https://www.patreon.com/example-dev","issue":42,"iat":1800000000,"exp":1800604800}'
)
VECTOR_TOKEN = (
    "jhi1.eyJ2IjoxLCJwbGF0Zm9ybSI6InBhdHJlb24iLCJhY2NvdW50IjoiZXhhbXBsZS1kZXYiLCJ1c2VySWQiOiIxMjM0NSIsImNhbXBhaWdu"
    "SWQiOiI2Nzg5MCIsImNhbXBhaWduVVJMIjoiaHR0cHM6Ly93d3cucGF0cmVvbi5jb20vZXhhbXBsZS1kZXYiLCJpc3N1ZSI6NDIsImlhdCI6MTgw"
    "MDAwMDAwMCwiZXhwIjoxODAwNjA0ODAwfQ.Kqcd4_x82AB892VD3N4dJ5sYzCh1SfVBwY5nKWMkhvQ"
)
NOW = 1800000001


def payload() -> dict:
    return json.loads(VECTOR_PAYLOAD_JSON)


class AttestationTests(unittest.TestCase):
    def assertRejected(self, token, reason=None, *, secret=VECTOR_SECRET, now=NOW):
        with self.assertRaises(AttestationError) as ctx:
            verify(token, secret, now=now)
        if reason is not None:
            self.assertEqual(str(ctx.exception), reason)

    def changed(self, **changes) -> str:
        data = payload()
        for key, value in changes.items():
            if value is ...:
                del data[key]
            else:
                data[key] = value
        return sign(data, VECTOR_SECRET)

    def test_vector_sign(self):
        self.assertEqual(json.dumps(payload(), separators=(",", ":")), VECTOR_PAYLOAD_JSON)
        self.assertEqual(sign(payload(), VECTOR_SECRET), VECTOR_TOKEN)
        self.assertEqual(sign_raw(VECTOR_PAYLOAD_JSON, VECTOR_SECRET), VECTOR_TOKEN)

    def test_vector_verify(self):
        self.assertEqual(verify(VECTOR_TOKEN, VECTOR_SECRET, now=NOW), payload())
        self.assertEqual(verify(f"  {VECTOR_TOKEN}\n", VECTOR_SECRET, now=NOW), payload())

    def test_wrong_secret_and_tampering(self):
        self.assertRejected(VECTOR_TOKEN, "bad signature", secret="other-secret")
        prefix, _, signature = VECTOR_TOKEN.split(".")
        forged_json = VECTOR_PAYLOAD_JSON.replace("example-dev", "someone-else")
        forged = base64.urlsafe_b64encode(forged_json.encode()).rstrip(b"=").decode()
        self.assertRejected(f"{prefix}.{forged}.{signature}", "bad signature")
        flipped = VECTOR_TOKEN[:-2] + ("B" if VECTOR_TOKEN[-2] == "A" else "A") + VECTOR_TOKEN[-1]
        self.assertRejected(flipped)

    def test_empty_secret(self):
        with self.assertRaises(AttestationError):
            sign(payload(), "")
        self.assertRejected(VECTOR_TOKEN, "no secret configured", secret="")

    def test_malformed(self):
        _, body, signature = VECTOR_TOKEN.split(".")
        self.assertRejected(None, "not a string")
        self.assertRejected("jhi1.only-two", "wrong segment count")
        self.assertRejected(VECTOR_TOKEN + ".extra", "wrong segment count")
        self.assertRejected(f"jhi2.{body}.{signature}", "wrong prefix")
        self.assertRejected(f"jhi1.{body}!.{signature}", "bad base64")
        self.assertRejected(f"jhi1.{body}.{signature}=", "bad base64")
        self.assertRejected(f"jhi1.{body}.{signature}é", "bad base64")
        self.assertRejected(sign_raw("{not json", VECTOR_SECRET), "bad JSON")
        self.assertRejected(sign_raw("[1]", VECTOR_SECRET), "payload is not an object")

    def test_hmac_is_over_received_bytes(self):
        # Same data, different spelling (spaces): valid only with its own signature.
        spaced = json.dumps(payload())
        self.assertNotEqual(spaced, VECTOR_PAYLOAD_JSON)
        self.assertEqual(verify(sign_raw(spaced, VECTOR_SECRET), VECTOR_SECRET, now=NOW), payload())
        body = base64.urlsafe_b64encode(spaced.encode()).rstrip(b"=").decode()
        self.assertRejected(f"jhi1.{body}.{VECTOR_TOKEN.split('.')[2]}", "bad signature")

    def test_expiry(self):
        self.assertEqual(verify(VECTOR_TOKEN, VECTOR_SECRET, now=1800604799)["issue"], 42)
        self.assertRejected(VECTOR_TOKEN, "expired", now=1800604800)
        self.assertRejected(VECTOR_TOKEN, "expired", now=1900000000)

    def test_default_now_uses_the_clock(self):
        self.assertRejected(self.changed(exp=1), "expired", now=None)
        self.assertEqual(verify(self.changed(exp=10**11), VECTOR_SECRET)["issue"], 42)

    def test_version_and_fields(self):
        self.assertRejected(self.changed(v=2), "unsupported version")
        self.assertRejected(self.changed(v="1"), "unsupported version")
        self.assertRejected(self.changed(v=True), "unsupported version")
        for key in ("platform", "account", "userId", "campaignId", "campaignURL", "issue", "iat", "exp"):
            self.assertRejected(self.changed(**{key: ...}), f"missing field: {key}")
        self.assertRejected(self.changed(issue="42"), "missing field: issue")
        self.assertRejected(self.changed(issue=True), "missing field: issue")
        self.assertRejected(self.changed(issue=0), "missing field: issue")
        self.assertRejected(self.changed(account=""), "missing field: account")
        self.assertRejected(self.changed(exp="1800604800"), "missing field: exp")
        nulls = verify(self.changed(campaignId=None, campaignURL=None), VECTOR_SECRET, now=NOW)
        self.assertIsNone(nulls["campaignId"])

    def test_non_ascii_matches_javascript_serialisation(self):
        token = sign({**payload(), "account": "café"}, VECTOR_SECRET)
        raw = attestation._b64url_decode(token.split(".")[1]).decode("utf-8")
        self.assertIn('"account":"café"', raw)
        self.assertEqual(verify(token, VECTOR_SECRET, now=NOW)["account"], "café")


if __name__ == "__main__":
    unittest.main()
