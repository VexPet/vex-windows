Drop a Vex update zip here, then say: Vex, update

The zip must contain manifest.json (version + per-file sha256 hashes).
An optional sidecar file named <zip>.sha256 can hold the sha256 of the zip itself.
Vex never downloads an update from the network. It verifies the zip, backs up
the current tree, applies the files, runs test_core --fast and vex_selftest,
and rolls back automatically if the tests fail.

Say "Vex, rollback" to restore the last update backup.
