# Where AI helps FloodGuard

AI is an operator assistant, not a flood authority. The app's weather ingestion, coverage map, route comparisons, and warning review stay usable without it.

1. **First: operator briefing.** Convert timestamped, aggregate readings into a short draft. Display the source and timestamp next to each quantitative claim. Keep separately verified text for the public alert. Record the model, version, and reviewer without logging the key. Test whether the drafts save reading and editing time.
2. **Next: drainage inspection triage.** Use deterministic time-and-location clustering to identify repeat incidents. Use AI only to suggest categories and summarize already reviewed, de-identified descriptions. Show the evidence alongside each suggestion; a local reviewer assigns, confirms and closes inspections. No unverified cause, closure or deployment should appear as fact. Compare precision and reviewer time against a no-AI queue before expanding.
3. **Then: translation drafts.** Use human-reviewed English and Kiswahili templates for actual warnings. AI can suggest edits for authorized reviewers, or draft additional languages only after local validation. Never rely on an unsupervised translation for evacuation instructions.

## Live Gemini pilot

Use a dedicated project key, enter it only through a hidden local prompt or managed server secret, and set `GEMINI_ADVISORY_MODEL` to a model the project actually has on its intended tier. Enable `FLOODGUARD_AI_ADVISORY_ENABLED` only in the operator test instance. Run one short check with non-sensitive test counts; it should report which provider answered without logging the credential. If the provider fails, maintain the deterministic summary. The local pilot launcher reports safe diagnostics (access, model, quota, timeout) and starts without AI if the check fails. Retry with the replacement key in a new terminal session; a successful check for a deleted key does not validate another project. Never enable billing by accident or make output availability part of the warning workflow.

[Google's Gemini API terms](https://ai.google.dev/gemini-api/terms) restrict sensitive data on unpaid services. Do not send names, phone numbers, precise device coordinates, raw reports, photos or private infrastructure details. Check professional-use, regional and age requirements before deployment. Keep the public app's content independent of Gemini.
