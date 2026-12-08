# Working on this repo

AI Lecture Editor: a graduation project that shortens lecture videos while keeping the
important concepts, in Arabic and English. Python backend. The roadmap is in
`docs/research/implementation-roadmap.md`.

## Architecture rules

1. Application time is integer milliseconds. Keep the source PTS and timebase next to it.
2. The edit plan (EDL) is the source of truth. Rendered video is derived.
3. Every stage writes an artifact. Later stages read persisted artifacts, not memory.
4. Every artifact has a Pydantic model and is validated before anyone reads it.
5. Important decisions go in `docs/decisions/`. The log is append-only and each record names
   a test that protects it.
6. Approval is enforced in the backend, tied to the artifact hash.

## Who owns what

Person A: repo structure, manifest, runner, approvals, dummy stages.
Person B: artifact schemas, data, annotation, evaluation harness and metrics.
Do not edit the other person's files without talking to them first.

## Style

Plain, small code. Comments only for non-obvious reasons. No emoji. Short docstrings.
Lowercase imperative commit messages. Run `make check` before committing.

## Rules for changes

- Work on a branch and open a pull request. Never force-push or rewrite shared history.
- Do not commit media files, datasets or anything under `projects/`.
- Ask before adding a dependency.
- Check the license before reusing code from another repo (`docs/references/`).
- Arabic and English must both keep working.
- Report evaluation results per language, not as one blended number.
