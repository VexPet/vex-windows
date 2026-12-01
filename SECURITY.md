# Vex memory security notes

Local encrypted memory for a single-user, single-machine desktop pet. No
network calls are made to obtain, wrap, or unwrap secrets. The Groq key,
if present, stays in the Windows User environment and is never written
into the memory store.

## Why classic DPAPI, not DPAPI-NG

Vex lives on one Windows 10 laptop, under one interactive user account.
Classic DPAPI (`CryptProtectData` / `CryptUnprotectData`, `CurrentUser`
scope) is the right fit:

- **Single user, single machine.** CurrentUser blobs are unlocked by the
  logged-on user's password-derived master key. That is exactly the
  boundary we want.
- **No Active Directory, no KDS, no GKDI.** DPAPI-NG (`NCryptProtectSecret`
  and friends) plus MS-GKDI / KDS / LAPS / gMSA patterns are designed for
  domain-scale, rotatable, often machine- or group-scoped secrets. None
  of that infrastructure exists here, and we do not want a domain
  dependency.
- **Simpler and already present.** The CryptoAPI entry points are in
  `crypt32.dll` on this laptop. We call them through `ctypes` so there is
  no pywin32 dependency and no extra install.
- **Default scope is CurrentUser.** We never set
  `CRYPTPROTECT_LOCAL_MACHINE`, so another account on the same PC cannot
  decrypt the blobs.

DPAPI-NG would add moving parts (protection descriptors, KDS roots, SID
targeting) without improving the threat model of a solo desktop pet.

## Credential Guard is irrelevant to these blobs

Credential Guard (when enabled) isolates LSA secrets and derived
credentials such as NTLM and Kerberos material in a virtualisation-based
security enclave. That is a different store and a different problem.

It does **not** change the behaviour of user-scope DPAPI. Vex's blobs
are protected by the user's logon credentials and DPAPI master keys in
the usual way, whether or not Credential Guard is on. We do not place
secrets in LSA, and we do not use NTLM/Kerberos tickets as wrapping
keys.

## Entropy guidance

Two layers, neither of which is a password:

1. **Fixed application entropy** baked into `vex_memory.py`
   (`APP_ENTROPY`). This is not a secret. It is an optional additional
   secret (`pOptionalEntropy`) passed into DPAPI so that another same-user
   application cannot casually call `CryptUnprotectData` on our blobs
   without also reproducing this constant.
2. **Per-install random salt** (32 bytes), generated once, itself stored
   as a DPAPI-protected blob using the fixed entropy, then mixed into the
   working entropy (`SHA-256(APP_ENTROPY || salt)`). The salt is not a
   secret on its own; it just makes two Vex installs under the same user
   distinct and stops a trivial copy-paste of the fixed string from being
   the only additional input.

Limits of this model:

- **Same-user malware is the ceiling.** Any code already running as this
  logged-on user can also call `CryptUnprotectData` if it also has the
  app entropy and the salt blob (both of which it can read from the app
  folder / store). DPAPI CurrentUser is not a defence against malware
  with the user's token. It is a defence against other users, casual
  file inspection, and other same-user apps that do not bother to mimic
  Vex.
- **Password reset caveats.** A *change* of the Windows password by the
  logged-on user keeps the DPAPI master keys. A *reset* (for example an
  administrator or a forgotten-password reset that does not supply the
  old password) can make existing CurrentUser blobs unrecoverable. There
  is no Vex-side back door.
- **Backups do not move between machines.** Copying `vex_memory.sqlite`
  to another PC, another Windows install, or even another user profile
  will not decrypt. The master keys stay with this user on this machine.
  Keep a local backup if you like, but treat a new laptop as a new
  store, not a restore target for the ciphertext.
- **UI is forbidden during (un)protect.** We pass
  `CRYPTPROTECT_UI_FORBIDDEN` so a background pythonw process never
  throws a DPAPI prompt.

The original JSON files (`memory.json`, `chat.json`, `dreams.json`,
`save.json`) are migrated in and then left on disk as plaintext
backups. They are not deleted. After you are comfortable with the
encrypted store, you may move those backups somewhere safer yourself;
Vex will not silently erase them.

## Exports, archives, and audit (Batches 02–04)

- Local JSON/CSV exports under `exports/` exclude tokens, keys, passwords and
  pending sensitive observations. Optional `.vexarc` archives use AES-256-GCM
  (the `cryptography` package if already installed, otherwise Windows CNG
  BCrypt). The archive key is random and stored DPAPI-protected in
  `vex_memory`; it is never written into the archive file or a log.
- OneDrive upload and a future read-only API exist only as stubs: they are
  off by default, require an explicit permission flag, and **do not** upload
  or bind any endpoint.
- The audit log (`audit.jsonl.dpapi`) is append-only and hash-chained, with
  each line DPAPI-protected. It records exports, permission changes, key and
  pairing-token rotations, decrypt failures, ACL changes, hunts and proposal
  decisions. Entries never include the token or key material itself.
- `Vex, rotate phone token` mints a new pairing token and keeps the previous
  one encrypted so it can be restored. The phone must rescan. Vex will not
  speak the token. `Vex, rotate archive key` likewise rotates the GCM key.
- Least privilege: Vex never requests elevation. The data directory can be
  restricted to the current user with `icacls` (`Vex, tighten acls`); if that
  would need admin, the attempt is skipped and audited as a failure.
- Vex cannot change his own security permissions or bypass safeguards.
  Permission flags in `vex_config.json` are flipped only by an explicit
  operator command or a hand edit of the file.
- Sensitive observations (credential, password, token, key, bank or card
  patterns) are never silently promoted into persistent or core memory.
