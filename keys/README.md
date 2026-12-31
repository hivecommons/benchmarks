# Hive signing-key registry

The registry of Ed25519 public keys that hive evidence bundles are signed under. One file per
hive:

```
keys/<hive_hash>.pub
```

* `<hive_hash>` is the same anonymous hive id that keys `data/fleet/<hive_hash>/`:
  `sha256("hivecommons-benchmarks/v1/" + hive id)[:16]`. Hive owners can copy it from their
  dashboard (Settings → Benchmarks) or compute it:
  `python3 -c "import hashlib,sys;print(hashlib.sha256(('hivecommons-benchmarks/v1/'+sys.argv[1]).encode()).hexdigest()[:16])" <hive-id>`
* The file holds exactly the public half of the hive's evidence signing key — 32 bytes, hex
  (64 characters) or base64, whitespace-trimmed. The private key never leaves the hive
  (`pkg/evidence/sign.go` in hivecommons/hive describes how hive holds and loads it).

## What a registered key does

`scripts/backfill-from-cluster.sh` resolves this registry for every hive it scrapes and passes
the key to `scripts/convert-evidence.py --verify-key`. A bundle that is not signed under that
key — unsealed, unsigned, or signed by a different key — is dropped before its records are
written, the same way a bundle whose seal hash no longer matches is dropped (#254). A hive
whose key is not registered publishes hash-checked records only: the run records
`key=missing` for it and says so in a WARN, and with `--require-keys` the run fails instead
(its records are withheld rather than published unverified).

Records are merged by stable id and the new copy wins, so registering a key also covers the
hive's already-published history: the next backfill run re-converts it and every bundle that
verifies replaces its older hash-checked record.

## Adding a key

Open a PR adding `keys/<hive_hash>.pub` with your hive's public key. Two rules hold the
registry's meaning:

1. **The key is attested by the hive's owner** (or a maintainer on their word), not by
   automation. A key fetched from the spoke by the pipeline itself would come from the same
   place as the bundles and would prove nothing — the registry is trusted because a human
   reviewed the commit that added it.
2. **One key per hive file, no extras.** Comments or multiple keys in one file fail the
   converter's key parsing and with it the run.

Public keys are not secrets; this directory is safe to commit and diff.
