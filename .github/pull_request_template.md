<!-- Title prefix: ✨ feature · 🐛 fix · 📖 docs · 📊 data · 🌱 other -->

## What

## Privacy checklist (data PRs)
- [ ] No `task.repo` unless the repo is public (`repo_consent: true`); no private repo names
- [ ] No logins, prompts, transcripts, finding text, paths or session ids
- [ ] Records anonymized; hive owner has not opted out (`benchmarks.publish: false`)
- [ ] `scripts/build-index.sh` passes locally
