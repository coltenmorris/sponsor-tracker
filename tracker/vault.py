"""Password encryption for the deal data and the deal pages.

The repo is public, so nothing readable about a deal is committed:
  * data/state.json, data/partnerships.csv and PARTNERSHIPS.md are saved as encrypted copies in
    vault/ (the plain files stay on the machine that ran the sync and are gitignored).
  * docs/index.html and docs/unanswered.html are published as a password screen. The real page
    is inside it, encrypted, and the browser decrypts it once the right password is typed.

Both use the SITE_PASSWORD secret: AES-256-GCM with a key derived by PBKDF2-SHA256. Anyone can
download the encrypted files and try passwords offline, so use a long passphrase.

Command line (for your own computer; asks for the password unless SITE_PASSWORD is set):
    python -m tracker.vault unlock   # vault/*.enc  -> data/ and PARTNERSHIPS.md
    python -m tracker.vault lock     # data/ and PARTNERSHIPS.md -> vault/*.enc
"""
from __future__ import annotations

import base64
import getpass
import gzip
import hashlib
import html
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = Path(__file__).resolve().parent.parent
ITERATIONS = 600_000
MAGIC = b"STV1"
# plain file (relative to the repo) -> encrypted copy
DATA_FILES = {"data/state.json": "vault/state.json.enc",
              "data/partnerships.csv": "vault/partnerships.csv.enc",
              "PARTNERSHIPS.md": "vault/PARTNERSHIPS.md.enc"}
LOCKED_PAGES = ("index.html", "unanswered.html")
# The pages share one fixed salt so a key the browser remembers keeps working after each sync.
# (The data files each get a random salt.)
PAGE_SALT = hashlib.sha256(b"winterscopex.com/sponsor-tracker pages v1").digest()[:16]


def derive_key(password: str, salt: bytes) -> bytes:
    if not password:
        raise ValueError("empty password")
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS)
    return kdf.derive(password.encode("utf-8"))


def encrypt_bytes(data: bytes, password: str) -> bytes:
    salt, iv = os.urandom(16), os.urandom(12)
    return MAGIC + salt + iv + AESGCM(derive_key(password, salt)).encrypt(iv, data, MAGIC)


def decrypt_bytes(blob: bytes, password: str) -> bytes:
    if blob[:4] != MAGIC:
        raise ValueError("not a vault file")
    salt, iv, ct = blob[4:20], blob[20:32], blob[32:]
    return AESGCM(derive_key(password, salt)).decrypt(iv, ct, MAGIC)  # raises InvalidTag if wrong


def lock_data(password: str, root: Path = ROOT) -> list[str]:
    """Encrypt each plain data file that exists into vault/. Returns the files written."""
    done = []
    for plain, enc in DATA_FILES.items():
        src = root / plain
        if src.exists():
            (root / enc).parent.mkdir(parents=True, exist_ok=True)
            (root / enc).write_bytes(encrypt_bytes(src.read_bytes(), password))
            done.append(enc)
    return done


def unlock_data(password: str, root: Path = ROOT) -> list[str]:
    """Decrypt each vault/*.enc back to its plain file. Returns the files written."""
    done = []
    for plain, enc in DATA_FILES.items():
        src = root / enc
        if src.exists():
            (root / plain).parent.mkdir(parents=True, exist_ok=True)
            (root / plain).write_bytes(decrypt_bytes(src.read_bytes(), password))
            done.append(plain)
    return done


def page_key(password: str) -> bytes:
    return derive_key(password, PAGE_SALT)


def lock_page(page: str, title: str, key: bytes) -> str:
    """The password screen that holds `page` compressed (encrypted data can't be), then encrypted with `key` (from page_key)."""
    iv = os.urandom(12)
    blob = base64.b64encode(iv + AESGCM(key).encrypt(iv, gzip.compress(page.encode("utf-8"), 9), None)).decode()
    return LOCK_TEMPLATE.replace("__TITLE__", html.escape(title)).replace(
        "__SALT__", base64.b64encode(PAGE_SALT).decode()).replace(
        "__ITER__", str(ITERATIONS)).replace("__BLOB__", blob)


def seal_json(obj, key: bytes) -> str:
    """JSON encrypted with a page key, in the format the browser reads and writes
    (docs/edits.enc for your manual changes, docs/summary.enc for the homepage)."""
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, json.dumps(obj, ensure_ascii=False).encode("utf-8"), None)
    return json.dumps({"v": 1, "iv": base64.b64encode(iv).decode(), "ct": base64.b64encode(ct).decode()})


def open_json(text: str, key: bytes):
    d = json.loads(text)
    pt = AESGCM(key).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["ct"]), None)
    return json.loads(pt.decode("utf-8"))


def read_edits(path: Path, password: str) -> dict:
    """Manual changes saved from the deal pages ({"deals": {deal_id: {...}}}). Empty if there are
    none, or if they were saved with a different password (they can't be read then)."""
    if not path.exists() or not password:
        return {}
    try:
        data = open_json(path.read_text(), page_key(password))
    except Exception:  # wrong password or damaged file; never crash the sync over it
        return {"_unreadable": True}
    return data if isinstance(data, dict) else {}


def lock_pages(out_dir: Path, password: str) -> list[str]:
    key = page_key(password)
    done = []
    for name in LOCKED_PAGES:
        p = out_dir / name
        if p.exists():
            title = "Deals" if name == "index.html" else "Unanswered"
            p.write_text(lock_page(p.read_text(), title, key))
            done.append(name)
    return done


def placeholder_pages(out_dir: Path) -> None:
    """Pages to publish when no password is set: no deal data, just a note."""
    for name in LOCKED_PAGES:
        title = "Deals" if name == "index.html" else "Unanswered"
        (out_dir / name).write_text(
            LOCK_TEMPLATE.replace("__TITLE__", title).replace("__SALT__", "").replace("__ITER__", "0")
            .replace("__BLOB__", ""))


LOCK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>__TITLE__ · Partnership Tracker</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text x=%2250%22 y=%2254%22 text-anchor=%22middle%22 dominant-baseline=%22middle%22 font-size=%2280%22>❄️</text></svg>">
<link rel="stylesheet" href="style.css">
</head>
<body>
<div class="thermal" aria-hidden="true"><i></i><i></i><i></i></div>
<header class="site">
  <div class="wrap">
    <a class="brand" href="/" title="Back to winterscopex.com">Home</a>
    <nav class="tabs" aria-label="winterscopex.com"><a href="/sponsor-tracker/">Deals</a><a href="/sponsor-tracker/unanswered.html">Unanswered</a><a href="/winter-ig/">Media kit</a><a href="/winter-ig/analytics.html">Analytics</a></nav>
  </div>
</header>
<main class="wrap lock">
  <h1 class="display">__TITLE__</h1>
  <form id="unlock" hidden>
    <p class="lede">This page is private. Enter the password to see the deals.</p>
    <label class="lock-field"><span>Password</span><input id="pw" type="password" autocomplete="current-password" required></label>
    <label class="lock-keep"><input id="keep" type="checkbox" checked> Remember on this device</label>
    <button type="submit" class="lock-go">Unlock</button>
    <p class="lock-msg" id="msg" role="alert"></p>
  </form>
  <p class="lede" id="off" hidden>The deal board is locked until a password is set. It comes back after the next sync.</p>
</main>
<script id="vault" type="application/octet-stream">__BLOB__</script>
<script>
(function () {
  var SALT = "__SALT__", ITER = __ITER__, KEY = "deals-key";
  var blob = document.getElementById("vault").textContent.trim();
  var form = document.getElementById("unlock"), msg = document.getElementById("msg");
  if (!blob || !window.crypto || !crypto.subtle) { document.getElementById("off").hidden = false; return; }
  var b64 = function (s) { return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); }); };
  var store = function () { try { return localStorage.getItem(KEY) ? localStorage : sessionStorage; } catch (e) { return null; } };
  if (!window.DecompressionStream) { var off = document.getElementById("off"); off.textContent = "Update this browser to open the deals. This version is too old."; off.hidden = false; return; }
  function open(raw, keep) {
    var data = b64(blob);
    return crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["decrypt"])
      .then(function (k) { return crypto.subtle.decrypt({ name: "AES-GCM", iv: data.slice(0, 12) }, k, data.slice(12)); })
      .then(function (buf) {
        // the page was compressed before it was encrypted
        return new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
      })
      .then(function (page) {
        // save the key first: the page reads it to load and save your edits
        if (keep != null) try { (keep ? localStorage : sessionStorage).setItem(KEY, btoa(String.fromCharCode.apply(null, raw))); } catch (e) {}
        // replace the lock screen only once it has finished loading; writing earlier (a remembered
        // password unlocks very fast) adds the page below the lock screen instead of replacing it
        var show = function () { document.open(); document.write(page); document.close(); };
        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show); else show();
      });
  }
  function derive(pw) {
    return crypto.subtle.importKey("raw", new TextEncoder().encode(pw), "PBKDF2", false, ["deriveBits"])
      .then(function (base) {
        return crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: b64(SALT), iterations: ITER }, base, 256);
      });
  }
  var saved = null; try { var s = store(); saved = s && s.getItem(KEY); } catch (e) {}
  (saved ? open(b64(saved)) : Promise.reject()).catch(function () {
    try { localStorage.removeItem(KEY); sessionStorage.removeItem(KEY); } catch (e) {}
    form.hidden = false; document.getElementById("pw").focus();
  });
  form.addEventListener("submit", function (e) {
    e.preventDefault(); msg.textContent = "Unlocking…";
    var keep = document.getElementById("keep").checked;
    derive(document.getElementById("pw").value).then(function (bits) {
      return open(new Uint8Array(bits), keep);
    }).catch(function () { msg.textContent = "That password didn't work."; document.getElementById("pw").select(); });
  });
})();
</script>
</body>
</html>
"""


def _password() -> str:
    pw = os.environ.get("SITE_PASSWORD") or getpass.getpass("Deals password: ")
    if not pw:
        sys.exit("No password given.")
    return pw


def main(argv: list[str] | None = None) -> int:
    cmd = (argv if argv is not None else sys.argv[1:] or [""])[0]
    if cmd == "lock":
        print("Encrypted:", ", ".join(lock_data(_password())) or "nothing to encrypt")
    elif cmd == "unlock":
        print("Decrypted:", ", ".join(unlock_data(_password())) or "no vault files found")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
