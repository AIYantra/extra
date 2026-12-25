"""QA-117/118: support-bundle redaction of credential shapes found by the v0.4.7 QA fuzz runs.

Secret-looking values are assembled at runtime so no secret-shaped literal sits in this file.
"""

from __future__ import annotations

import time

import pytest

from extra.core import support_bundle as sb

JWT = ".".join(["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "1c2VyIjoicWEifQ", "c2lnbmF0dXJlZmFrZQ"])
GH = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
AWS_KEY_ID = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
AWS_SECRET = "wJalrXUtnFEMI" + "/K7MDENG/bPxRfiCYEXAMPLEKEY"
OPENAI = "sk-" + "proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"

# (label, line, substring that must not survive)
SECRET_CASES = [
    ("key=value token", "token=SECRETVALUE1234567890", "SECRETVALUE1234567890"),
    ("relay key in prose", "using key extra_rel_" + "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6", "a1b2c3d4e5f6a7b8"),
    ("oauth access token", "access extra_tok_" + "0123456789abcdef0123456789abcdef", "0123456789abcdef0123"),
    ("JWT", "session " + JWT, "c2lnbmF0dXJlZmFrZQ"),
    ("Bearer header", "Authorization: Bearer abcdefghijklmnop1234567890", "abcdefghijklmnop1234567890"),
    ("multi-pair Cookie", "Cookie: a=1; session=COOKIESECRETVALUE99; theme=dark", "COOKIESECRETVALUE99"),
    ("Set-Cookie", "Set-Cookie: sid=SETCOOKIESECRET77; Path=/; HttpOnly", "SETCOOKIESECRET77"),
    ("spaced password", "password: my secret phrase here", "secret phrase"),
    ("passphrase", "passphrase=correct horse battery staple", "correct horse"),
    ("license key", "license EXTRA-PRO-LIFETIME-AB12-CD34-EF56-GH78", "AB12-CD34"),
    ("ext_live key", "key ext_live_" + "abcdef0123456789abcdef", "abcdef0123456789abcdef"),
    (
        "long hex run",
        "digest 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "9f86d081884c7d659a2f",
    ),
    ("pwd=", "pwd=hunter2hunter2", "hunter2hunter2"),
    ("creds=", "creds=user:SuperSecretPass1", "SuperSecretPass1"),
    ("dsn=", "dsn=postgres://u:DBPASSWORD99@host/db", "DBPASSWORD99"),
    ("flag --password value", "run --password CLIFLAGSECRET55 --verbose", "CLIFLAGSECRET55"),
    ("flag --token value", "run --token FLAGTOKENSECRET77 --verbose", "FLAGTOKENSECRET77"),
    ("flag --token=value", "run --token=FLAGEQSECRET88 --verbose", "FLAGEQSECRET88"),
    ("flag quoted value", 'run --password "quoted secret value" x', "quoted secret"),
    ("connection_string", "connection_string=Server=x;Password=CONNSTRSECRET1;", "CONNSTRSECRET1"),
    ("git URL user:token", f"origin https://octocat:{GH}@github.com/org/repo.git", GH[4:20]),
    ("git URL token only", f"origin https://{GH}@github.com/org/repo.git", GH[4:20]),
    ("GitHub token bare", f"using {GH} for push", GH[4:20]),
    ("AWS access key id", f"aws_access_key_id {AWS_KEY_ID}", AWS_KEY_ID[4:]),
    ("AWS key id bare", f"found {AWS_KEY_ID} in env", AWS_KEY_ID),
    ("AWS secret in prose", f"secret is {AWS_SECRET} ok", AWS_SECRET[:20]),
    ("OpenAI-style key", f"key {OPENAI}", OPENAI[8:]),
    ("URL query token", "GET /x?access_token=QUERYTOKENVALUE123&b=1", "QUERYTOKENVALUE123"),
    ("basic auth URL", "https://admin:BASICAUTHPASS99@internal.example.com/x", "BASICAUTHPASS99"),
    ("basic auth URL, host without a dot", "redis://default:REDISPASS4321@cache:6379/0", "REDISPASS4321"),
    ("basic auth URL, no first-char leak", "https://admin:Zpassword@internal.example.com/", "Z"),
    ("generic key name credential_x", "credential_blob: BLOBSECRETVALUE9", "BLOBSECRETVALUE9"),
    ("pass: value", "pass: PASSKEYVALUE55", "PASSKEYVALUE55"),
]


@pytest.mark.parametrize(("label", "line", "secret"), SECRET_CASES, ids=[c[0] for c in SECRET_CASES])
def test_secret_shapes_are_redacted(label: str, line: str, secret: str) -> None:
    out = sb.redact_text(line)
    assert secret not in out, f"{label}: {out}"


def test_basic_auth_url_keeps_host_and_user_but_not_password() -> None:
    out = sb.redact_text("https://admin:Zpassword@internal.example.com/x")
    assert out == "https://admin:[REDACTED]@internal.example.com/x"


def test_structured_secrets_redacted_and_flags_kept() -> None:
    data = {
        "relay_token": "SECRETTOKENVALUE1234",
        "token_configured": True,
        "password": "PLAINPASSWORD99",
        "pwd": "SHORTPWD1234",
        "device_id": "dev_abc",
        "count": 3,
    }
    red = sb.redact_data(data)
    blob = str(red)
    assert "SECRETTOKENVALUE1234" not in blob
    assert "PLAINPASSWORD99" not in blob
    assert "SHORTPWD1234" not in blob
    assert red["token_configured"] is True
    assert red["device_id"] == "dev_abc"
    assert red["count"] == 3


def test_status_text_with_boolean_after_secret_key_is_kept() -> None:
    """QA-118: a boolean status word is not a secret and must not blank the rest of the line."""
    out = sb.redact_text("relay status token_configured=True connected=True")
    assert out == "relay status token_configured=True connected=True"
    assert sb.redact_text("password_set: false, user=bob") == "password_set: false, user=bob"
    # A real value after the same key is still removed to the end of the line.
    assert "hunter2" not in sb.redact_text("token_configured=hunter2 connected=True")


BENIGN_CASES = [
    "starting engine on 127.0.0.1:8000",
    "https://example.com/docs/page?lang=en",
    "origin https://github.com/org/repo.git",
    "run --verbose --token --debug",
    "tests passed=12 failed=0 skipped=2",
    "compass=north author=bob ping=ok",
    "connected=True mode=standard",
    "user@example.com wrote the note",
]


@pytest.mark.parametrize("line", BENIGN_CASES)
def test_benign_lines_are_unchanged(line: str) -> None:
    expected = line.replace("user@example.com", "u***@example.com")
    assert sb.redact_text(line) == expected


def test_email_is_masked() -> None:
    assert "person.name" not in sb.redact_text("signed in as person.name@example.com")


@pytest.mark.parametrize(
    "line", ["x" * 1_000_000, "token" + "a" * 1_000_000, "--password " + "a" * 1_000_000]
)
def test_huge_lines_stay_fast(line: str) -> None:
    start = time.perf_counter()
    sb.redact_text(line)
    assert time.perf_counter() - start < 2.0
