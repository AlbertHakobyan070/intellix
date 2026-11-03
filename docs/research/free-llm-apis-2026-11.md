# Free LLM API sources for the DS Agents fallback chains (snapshot 2026-11-03)

> Research note, read 2026-11-03. No sign-ups, keys, or calls to FreeLLMAPI or to any endpoint that needs credentials:
> only public docs, public status pages and OpenRouter's keyless `/models` listing. A tag such as [G2] after a number
> points to §7 (URL + access date). Free tiers change often: re-check a number at its source before you rely on it.

## 1. Summary

As of 2026-11-03, the free sources worth routing to are Groq, Cloudflare Workers AI, the Google Gemini API free tier,
NVIDIA's build.nvidia.com trial and Mistral's Free mode. OpenRouter `:free` models still exist, but there are few
(14 of 451 models [O4]) and they come and go. SambaNova's free tier (20 requests/day per model [B1]) and Cohere
trial keys (1,000 calls/month [K1]) are last-resort fallbacks only. Several sources from 2025 have gone or are no
longer free: GitHub Models was retired on 2026-07-30 [H1]; Cerebras has no renewing free tier, only a $5 trial that
expires after 30 days and needs a verified payment method [C1]; Hugging Face gives free accounts no monthly credits
[F1]; Together offers no free trial [T1]; Ollama Cloud now lists pay-as-you-go only [L1]. Data use splits the field.
Groq and Cloudflare say they do not retain or train on prompts by default [Q3][W3]. Gemini's free tier, Mistral's
Free mode (opt-out available), NVIDIA's trial and Cohere's trial may use prompts to improve products or models
[G1][G3][M1][N1][K2]. FreeLLMAPI's `auto` mode picks the upstream provider per request [S1], so treat it as `cloud_ok` only
unless its pool holds only non-training providers. `local_only` stays on Ollama or LM Studio, with Ollama's cloud
features switched off (§4).

## 2. Providers

| Provider | Free tier now | Limits | Notable free models | OpenAI-compatible | Trains on free-tier data | Armenia | Sign-up | Reliability signals |
|---|---|---|---|---|---|---|---|---|
| Google Gemini API (AI Studio) | Yes, for Flash, Flash-Lite and Gemma 4 only; Gemini 4 Argon and 3.1 Pro Preview have no free tier [G1] | Set per project and shown in AI Studio; the docs give no numbers; RPD resets at midnight Pacific [G2] | `gemini-3.8-flash` (thinking; 1,048,576 in / 65,536 out [G5]), `gemini-3.5-flash-lite` (1,048,576 in [G6]), `gemini-3.6-flash`, Gemma 4 [G1] | Yes (beta): `generativelanguage.googleapis.com/v1beta/openai/` [G8] | **Yes**: "Used to improve our products": Yes on free, No on paid [G1]; "human reviewers may read, annotate, and process your API input and output" [G3] | Listed [G4] | Google account and an "active project", no billing [G2]; 18+, "professional or business purposes" only [G3] | Status page [R1]; the old ai.google.dev docs URLs now redirect to aistudio.google.com [G2]; `gemini-2.5-flash` routes to `gemini-3.5-flash-lite` from 2026-12-01 [G7] |
| Groq | Yes, Free tier; a payment method is needed only to upgrade [Q2] | At most 30 RPM, 1K RPD, 8K TPM, 200K TPD per model for `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`; the docs table is labelled "base limits for the Developer plan", and the console shows the org's own values; limits apply per organisation [Q1] | `openai/gpt-oss-120b` (131,072 ctx, 65,536 out), `llama-3.3-70b-versatile`, preview `qwen/qwen3.8-27b`, `minimaxai/minimax-m2.7` (196,608 ctx) [Q4] | Yes: `api.groq.com/openai/v1` [Q5] | **No**: "By default, Groq does not retain customer data for inference requests"; logs for reliability and abuse are kept up to 30 days; any customer can turn on ZDR [Q3] | No official country list found (not verified) | Account; no card for Free [Q2] | groqstatus.com [R1]; preview models "may be discontinued at short notice" [Q4]; 8K TPM blocks long prompts [Q1] |
| Cerebras | **No renewing free tier**: a trial of $5 credits after adding a verified payment method, which expire 30 days later [C1] | Trial: 5 RPM, 1M TPD for `gpt-oss-120b` [C1] | `gpt-oss-120b`, `qwen-3.8-27b` [C1] | Not checked (no free tier) | Not checked | Not verified | Verified payment method [C1] | status.cerebras.ai [R1]; drop it from free pools |
| OpenRouter (`:free` models) | Yes, 14 of 451 models on 2026-11-03 [O4] | 20 RPM; 50 RPD with under 10 credits ever bought, 1,000 RPD with 10 or more [O1] | `nvidia/nemotron-3-ultra-550b-a55b:free` (1,000,000 ctx), `nvidia/nemotron-3.5-lightning:free`, `google/gemma-4-31b-it:free` (262,144), `cohere/north-mini-code:free` [O4] | Yes: `openrouter.ai/api/v1` [O5] | **Unclear**: "Some Models may store or train on your Inputs" [O3]; the free endpoints are served by NVIDIA, Google AI Studio and Cohere [O4]; an account setting stops routing to providers that train [O2] | No list; ToS §5.7 bars geo-restricted models and getting around them with VPNs [O3] (not verified) | Account; no card for 50 RPD [O1] | Status page [R1]; 2 free models expire 2026-11-04 [O4]; the ARGUS run hit "free-models-per-day" and "unavailable for free" [P5] |
| Mistral (Free mode) | Yes, "Free mode" with an included monthly usage [M4] | Per workspace, under Admin › API › Limits; not published [M4] | Mistral's own models (which ones Free mode includes: not verified) | Yes, via the OpenAI SDK with `api.mistral.ai/v1` [M5] | **Yes, with opt-out**: in Free mode "we may use your data (input and output)" [M1]; turn off "Anonymous improvement data" under Admin › Privacy [M2] | No list found (not verified) | Account; "no credit card required" [M3]; phone: not verified | Status page returned 403 to a script [R1]; limits not published |
| GitHub Models | **Retired on 2026-07-30** [H1] | n/a | n/a | n/a | n/a | n/a | n/a | Remove it from every chain |
| Cloudflare Workers AI | Yes: 10,000 neurons/day on Workers Free and Paid, reset at 00:00 UTC; on Free, requests fail with an error after that [W1] | 300 RPM for text generation [W2]; 10,000 neurons buy about 314K input or 147K output tokens of `gpt-oss-120b`, or about 2.16M input tokens of `qwen3-30b-a3b-fp8` (my arithmetic from [W1]'s prices) | `gpt-oss-120b`, `llama-3.3-70b-instruct-fp8-fast`, `qwen3-30b-a3b-fp8`, `kimi-k2.5` (`kimi-k2.6` needs a paid plan) [W1] | Yes: `api.cloudflare.com/client/v4/accounts/<id>/ai/v1` [W4] | **No**: "does not use Customer Content processed by Workers AI to train AI models" [W3] | No list found; the owner's Cloudflare account already runs the tunnel | Cloudflare account | cloudflarestatus.com [R1]; a hard daily cap |
| NVIDIA build.nvidia.com (NIM trial) | Yes, as a trial for "internal testing and evaluation purposes, not in production" [N1] | Per key; it varies by model, use case and traffic (moderator post [N2]); users report 40 RPM [N3] | `deepseek-ai/deepseek-v4-pro`, `moonshotai/kimi-k3`, `nvidia/nemotron-3-ultra-550b-a55b`, `openai/gpt-oss-120b`, `z-ai/glm-5.3` [N4] | Yes: `integrate.api.nvidia.com/v1` [N4] | **Yes**: §3.3 collects user content "to improve NVIDIA products and services, including AI models" [N1] | No list; §15.4 requires export and sanctions compliance [N1] (not verified) | NVIDIA account (phone: not verified) | The ARGUS run got "ResourceExhausted" from NVIDIA through FreeLLMAPI [P5] |
| SambaNova Cloud | Yes: the Free Tier applies while no payment method is linked [B1] | 20 RPM, 20 RPD, 200,000 TPD per model [B1] | `DeepSeek-V3.1`, `DeepSeek-V3.2` (preview), `gpt-oss-120b`, `Meta-Llama-3.3-70B-Instruct`, `gemma-4-31B-it` (preview) [B1] | Yes: `api.sambanova.ai/v1` [B3] | **No (per the DPA)**: prompts are "retained for no more than 30 days solely for security, fraud and abuse monitoring", and customer personal data is not used for training; whether the DPA covers free accounts is not stated [B2] | Not verified | Account, no payment method [B1] | status.sambanova.ai [R1]; 20 RPD makes it an emergency fallback |
| Together AI | **No**: it "does not currently offer free trials"; a $5 minimum purchase [T1] | n/a | n/a | Not checked | Not checked | Not verified | $5 purchase [T1] | Not a free source |
| Hugging Face Inference Providers | **No** for free accounts: no monthly credits; PRO gets $2.00/month [F1] | n/a | Routes to many providers | Yes: `router.huggingface.co/v1` [F1] | Depends on the provider (not checked) | Not verified | Buy credits or PRO [F1] | Not a free source |
| Cohere (trial key) | Yes | 20 RPM per chat model; 1,000 API calls/month [K1] | Command A family [K1] | Yes: `api.cohere.ai/compatibility/v1` [K5] | **Yes (R&D)**: "We may use this input and output data to conduct research and development", de-identified first [K2] | Not on the restricted list (Belarus, China incl. Hong Kong and Macau, Cuba, Iran, North Korea, Russia, Syria) [K4] | Account; a trial key is issued; ToS §14 bars "personal, family or household purposes" [K3] | status.cohere.com [R1] |
| Z.ai (GLM) | Yes: GLM-4.7-Flash, GLM-4.5-Flash, GLM-4.6V-Flash are free [Z1] | Not published (not verified) | GLM-4.7-Flash, GLM-4.5-Flash [Z1] | Not verified | **Unclear**: the privacy policy lists model training for individual users; the API DPA limits use to providing the service [Z2] | Not verified | Not verified | The status page did not answer [R1] |
| Ollama Cloud | **No free allowance listed**: pay-as-you-go, 3 concurrent requests [L1] | n/a | `gpt-oss:120b`, `kimi-k3`, `deepseek-v4-pro` (paid) [L1] | Yes, a subset of the API, at `ollama.com/v1` with a key [L2][L4] | **No**: "Prompt or response data is never logged or trained on" [L1] | Not verified | ollama.com account | A data-policy hazard for `local_only` (§4) |
| Vercel AI Gateway | Yes: a monthly free credit for a subset of models (the current docs do not state the amount) [V1][V2] | Per model, lower than paid; 429 when exceeded [V1] | Free-tier subset (not verified) | Yes, by changing the OpenAI SDK's base URL [V2] | The gateway itself keeps no prompts; providers vary; per-request ZDR only on Pro and Enterprise [V1][V2] | Not verified | Vercel account and a valid payment method before free credits work [V2] | vercel-status.com [R1] |
| OVHcloud AI Endpoints (anonymous) | Yes, without a key | 2 RPM per IP per model [X1] | Not checked | Not checked | Not checked | Not verified | None | 429 above the limit [X1]; too small for the team |

## 3. Recommended fallback order per role class

The team's seven agents are `intake`, `planner`, `researcher`, `data_engineer`, `analyst`, `reporter` and `critic`;
statistics and ML are desks of `analyst`, not separate agents [P3]. Engines bind per engine role (24 roles, four tiers
[P3]), so the orders below are per class of roles. Put the keys into FreeLLMAPI for its `auto` pool (every tier of the
`freellmapi` provider asks for `auto` today [P1]). Also declare pinned direct providers in `ds_agents_engines.json` for
judges (another model family, D11 [P3]) and for `redacted` projects (§4). Groq, Gemini and OpenRouter are already there;
Cloudflare and NVIDIA would be new `openai_compatible` entries. The `groq` entry's `rpm_limit: 25` [P1] sits below the
docs' 30 RPM [Q1]. FreeLLMAPI also accepts `auto:fast`, `auto:smart`, a named profile or a model id [S1]; whether a
profile can be limited to chosen providers is not verified.

**A. Cheap and fast routing and chat**: `intake.classify`, `intake.clarify`, `knowledge.route`, `util.extract`, `util.title`,
`report.summary`, `memory.episode`, `data.profile_summary`, `util.digest_output`, plus `chat.answer` (strong tier, raises).
- Order: Groq `openai/gpt-oss-20b` (`openai/gpt-oss-120b` for `chat.answer`) → Cloudflare `qwen3-30b-a3b-fp8` or
  `gpt-oss-120b` → Gemini `gemini-3.5-flash-lite` (`cloud_ok` only) → FreeLLMAPI `auto` (`cloud_ok` only) → the role's
  degradation (`rules_classification`, `rules_routing`, `timestamp_title`, `head_tail_truncation`, …).
- Why: the first two keep no prompts by default and allow up to 30 and 300 requests per minute [Q1][W2]. Gemini adds volume
  but trains on free-tier prompts [G1].
- `redacted`: Groq → Cloudflare → local → degradation.

**B. Coding**: `code.write`, `code.repair`, `design.schema` (all raise when the chain is exhausted).
- Order (`cloud_ok`): Gemini `gemini-3.8-flash` → NVIDIA `deepseek-ai/deepseek-v4-pro` or `moonshotai/kimi-k3` →
  Cloudflare `gpt-oss-120b` → Groq `openai/gpt-oss-120b` (short repairs only) → a local Ollama model → raise.
- Why: Gemini 3.8 Flash pairs 1,048,576 input with 65,536 output tokens, and Google describes it as built for software
  engineering [G5][G7]. NVIDIA hosts the strongest open coding models, but only on evaluation terms [N1]. Groq's 8K TPM
  [Q1] fits only short prompts.
- `redacted`: Cloudflare `gpt-oss-120b` → Groq `openai/gpt-oss-120b` → Mistral Free mode with training turned off (limits
  unknown, so measure first) → local → raise.

**C. Reasoning and critic**: writers `plan.draft`, `plan.repair`, `method.select`, `specialist.reason`; judges
`plan.review`, `review.critique`, `review.grounding`, `eval.judge`.
- Writers (`cloud_ok`): Gemini `gemini-3.8-flash` with high thinking → NVIDIA `deepseek-ai/deepseek-v4-pro` or
  `nvidia/nemotron-3-ultra-550b-a55b` → Groq `openai/gpt-oss-120b` → SambaNova `DeepSeek-V3.2` (20 RPD [B1]) → raise
  (`method.select` degrades to `owner_choice_gate`).
- Judges: bind a pinned direct provider from a family other than the writer's. With `auto` writers, the family is known
  only after the call (`routed_via` [P4]), so pin the writers too. Use Gemini `gemini-3.8-flash` when the writers are Claude
  or gpt-oss, and Groq `openai/gpt-oss-120b` when the writer was Gemini. Then fall back to the role's banner
  (`unreviewed_plan_banner`, `unreviewed_output_banner`; `review.grounding` leaves claims unjudged).
- Why: free Gemini has no Pro-class model [G1], so the thinking Flash model and NVIDIA's large open models are the
  strongest free reasoners. Judges need a key of their own: in the 2026-10-25 ARGUS run on the free proxy, 0 of 73
  findings were judged, and 9 of 9 grounding batches failed with 429 [P5].
- `redacted`: Groq `openai/gpt-oss-120b` → Cloudflare `kimi-k2.5` or `gpt-oss-120b` → SambaNova → the banner or raise.

**D. Long-context reading**: `knowledge.digest`, `knowledge.synthesize`, `report.section`, and large `util.digest_output`.
- Order (`cloud_ok`): Noetrix `/search` or `/evidence_pack` first, to read excerpts rather than whole files (D16 [P3]) →
  Gemini `gemini-3.5-flash-lite` for digests and `gemini-3.8-flash` for synthesis (1,048,576 input tokens [G5][G6]) →
  OpenRouter `nvidia/nemotron-3-ultra-550b-a55b:free` (1,000,000 ctx [O4]; 50 RPD without credits [O1]) → Cloudflare
  `qwen3-30b-a3b-fp8` (about 2.16M input tokens/day [W1]; context window not checked) → `skip_item` for
  `knowledge.digest`, raise for `knowledge.synthesize`.
- Why: only Gemini and the NVIDIA-served OpenRouter models offer windows near 1M tokens for free. Groq's 8K TPM [Q1]
  rules it out.
- `redacted`: Cloudflare → local → skip or raise. Most `knowledge.digest` input is fetched web text, but the project's
  policy still covers whatever project context the prompt carries.

## 4. Data-policy guidance

- **What the code enforces today.** Under `local_only`, the facade refuses every provider that is not `locality: local`,
  and V015 rejects a plan without a local engine [P2]. `cloud_ok` and `redacted` differ only in what the egress filter lets
  into a prompt (up to 20 masked sample rows under `cloud_ok`, none under `redacted` [P2]). Nothing checks yet whether a
  provider trains on prompts.
- **`cloud_ok` only** (the free tier may train on prompts, show them to reviewers, or has an unclear policy): the Gemini
  free tier [G1][G3]; Mistral Free mode until the opt-out toggle is off [M1][M2]; the NVIDIA trial [N1]; the Cohere trial
  [K2]; OpenRouter `:free` [O3]; Z.ai [Z2]; FreeLLMAPI `auto`, which inherits the least protective upstream in its pool
  [S1]. The driver records the serving upstream from `x-routed-via` as `routed_via` [P4], so a FreeLLMAPI call can be
  audited after the fact but not stopped beforehand. Even under `cloud_ok`, Google says "Do not submit sensitive,
  confidential, or personal information to the Unpaid Services" [G3]. The masked sample rows that `cloud_ok` allows may
  be read by human reviewers there.
- **Also acceptable for `redacted`**: Groq (no retention by default; turn on ZDR [Q3]); Cloudflare Workers AI [W3];
  SambaNova (DPA [B2]; whether it covers free accounts is not stated); Mistral with the toggle off [M2]; Gemini only on a
  billed project, where it shows "No" [G1]. This last point matters for the `hybrid` profile's Gemini judge [P1].
- **`local_only` uses local models only**: `ollama` and `lmstudio`, both `locality: local` [P1]. FreeLLMAPI stays `cloud`
  even though its pool can include a local endpoint [S1]. One trap: a signed-in Ollama server runs `:cloud` models on
  ollama.com through the same `localhost:11434` API [L2][L4], while the `ollama` provider still says `locality: local`.
  On the machine that serves `ollama`, set `OLLAMA_NO_CLOUD=1` (or `"disable_ollama_cloud": true` in
  `~/.ollama/server.json`) [L3], and never bind a `:cloud` model.
- **Enforcement would need an ADR.** Blocking training providers under `redacted` needs a provider attribute (for example
  `trains_on_prompts`) and a check in the facade and the compiler. That changes D17 and the TRD's data-policy table, so it
  needs an ADR. Until then, keep `redacted` projects on a profile whose engines are all in the list above.

## 5. Risks and how a chain should degrade

- **Free tiers disappear**: GitHub Models was retired [H1]; Cerebras is trial-only [C1]; Hugging Face has no free credits
  [F1]; Together has no free trial [T1]; Ollama Cloud is pay-as-you-go [L1]. Plan for any source to vanish between runs.
- **Models come and go**: OpenRouter had 14 free models out of 451, and 2 expire on 2026-11-04 [O4]. Groq preview models
  may be discontinued at short notice [Q4]. Gemini 2.5 is deprecated [G7]. The ARGUS run hit an OpenRouter 404 "unavailable
  for free" [P5]. `model_from_preferences` resolves at run start and the run pins its snapshot [P2], so a model retired
  mid-run shows up as a failed attempt and a fallback.
- **Rate limits are opaque and change**: Gemini, Groq (Free) and Mistral show limits only in their consoles [G2][Q1][M4].
  NVIDIA's limit varies with load [N2]. The free-proxy ARGUS run lost every grounding batch to 429 [P5].
- **Terms change and restrict**: Gemini's terms (effective 2026-03-23) allow "professional or business purposes" only
  [G3]. NVIDIA's trial excludes production [N1]. Cohere's ToS bars personal use [K3]. OpenRouter's terms (updated 2026-08-31)
  forbid using VPNs or proxies to reach geo-restricted models [O3]. FreeLLMAPI calls itself "personal experimentation and
  learning, not production" and says upstream terms still apply through the proxy [S1]. Its own May 2026 review rates
  Gemini and NVIDIA "caution" and Cohere "avoid" [S2].
- **Unvetted gateways**: FreeLLMAPI's catalogue also lists community and reseller gateways (for example AI Horde and
  ElectronHub) [S3], whose data handling I did not verify. Keep them out of any pool that carries project data.

How to degrade (named, never silent):
1. For each engine, the facade makes up to 3 tries with backoff, honouring Retry-After, and keeps waiting on a 429 while
   `quota_wait_s` lasts. Then it moves to the next fallback. Every attempt leaves a `CallRecord` with the served model and
   `routed_via` [P6][P4].
2. Count each upstream key once. FreeLLMAPI `auto` and a direct provider whose key also sits in FreeLLMAPI's pool share
   one quota, so they are not two fallbacks.
3. Any other exhausted chain ends in the role's policy [P3]: a named degradation (with an event and a banner, such as
   `rules_classification` or `unreviewed_output_banner`), `skip_item` with the gap listed, or a raise for `MUST_RAISE`
   roles. But when every engine ends on a 429, the facade raises `QuotaExhausted` whatever the policy, latches those
   providers out for 60 s, and pauses the run (`paused_quota`) [P6][P2]. Ending cheap chains with a local model keeps a
   429 storm on the free clouds from pausing the run.
4. Keep judges on their own key and model family. When a judge resolves to the writer's family, show the diversity
   banner [P2].
5. Re-check this note when a burst of 429s or a "model not found" 404 appears, and before any milestone that changes
   engine profiles.

## 6. Not verified

- Gemini free-tier RPM, RPD and TPM (shown only in AI Studio); Groq Free-plan values for this org; Mistral Free-mode limits,
  which models it includes, and its phone check; an official NVIDIA RPM (40 RPM is user-reported [N3]); phone checks at Gemini,
  Groq and NVIDIA.
- Armenia availability for every provider except Gemini (listed) and Cohere (not on its restricted list).
- Z.ai's limits, its OpenAI-compatible endpoint, and its training stance for individual API users; Vercel's monthly
  credit amount; per-endpoint data policy for OpenRouter `:free` models; whether SambaNova's DPA covers free accounts; the
  context window of Cloudflare's `qwen3-30b-a3b-fp8`.
- The owner's installed FreeLLMAPI version and key pool (not inspected, by rule).

## 7. Sources (all accessed 2026-11-03)

- [S1] https://github.com/tashfeenahmed/freellmapi (README: 34 providers, `auto` routing, `X-Routed-Via`, Disclaimer)
- [S2] https://raw.githubusercontent.com/tashfeenahmed/freellmapi/main/docs/en/architecture/00-high-level-index.md (terms review, May 2026)
- [S3] https://freellmapi.co/models
- [G1] https://aistudio.google.com/docs/pricing
- [G2] https://aistudio.google.com/docs/rate-limits
- [G3] https://aistudio.google.com/docs/terms (effective 2026-03-23)
- [G4] https://aistudio.google.com/docs/available-regions
- [G5] https://aistudio.google.com/docs/models/gemini-3.8-flash · [G6] https://aistudio.google.com/docs/models/gemini-3.5-flash-lite
- [G7] https://aistudio.google.com/docs/models
- [G8] https://aistudio.google.com/docs/openai
- [Q1] https://console.groq.com/docs/rate-limits (markdown source: https://console.groq.com/docs/rate-limits.md)
- [Q2] https://console.groq.com/docs/billing-faqs
- [Q3] https://console.groq.com/docs/your-data
- [Q4] https://console.groq.com/docs/models · [Q5] https://console.groq.com/docs/openai
- [C1] https://inference-docs.cerebras.ai/support/rate-limits
- [O1] https://openrouter.ai/docs/api-reference/limits
- [O2] https://openrouter.ai/docs/features/privacy-and-logging
- [O3] https://openrouter.ai/terms (last updated 2026-08-31)
- [O4] https://openrouter.ai/api/v1/models and `/api/v1/models/<id>/endpoints` (keyless listing, read 2026-11-03)
- [O5] https://openrouter.ai/docs/quickstart
- [M1] https://help.mistral.ai/en/articles/347617-do-you-use-my-user-data-to-train-your-artificial-intelligence-models
- [M2] https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training (updated 2026-09-03)
- [M3] https://docs.mistral.ai/getting-started/quickstarts/studio/activate-and-generate-api-key · [M4] https://docs.mistral.ai/admin/user-management-finops/tier
- [M5] https://docs.mistral.ai/resources/migration-guides
- [H1] https://github.blog/changelog/2026-07-30-github-models-is-now-retired/ and https://docs.github.com/en/github-models/use-github-models/prototyping-with-ai-models
- [W1] https://developers.cloudflare.com/workers-ai/platform/pricing/ (updated 2026-10-20)
- [W2] https://developers.cloudflare.com/workers-ai/platform/limits/ (updated 2026-09-17) · [W3] https://developers.cloudflare.com/workers-ai/platform/privacy/ (updated 2026-10-16)
- [W4] https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/ (updated 2026-09-18)
- [N1] https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf (§1.2, §2.3, §3.3, §15.4)
- [N2] https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420 (moderator, 2026-04-29)
- [N3] https://forums.developer.nvidia.com/t/request-for-nvidia-build-api-rate-limit-increase-40-rpm-200-rpm/378450 (users, 2026-07-29)
- [N4] https://docs.api.nvidia.com/nim/reference/llm-apis (updated 2026-10-23)
- [B1] https://docs.sambanova.ai/docs/en/models/rate-limits · [B3] https://docs.sambanova.ai/docs/en/get-started/api-keys-urls
- [B2] https://sambanova.ai/data-processing-agreement-sambanova
- [T1] https://support.together.ai/articles/1862638756-changes-to-free-tier-and-billing-july-2025
- [F1] https://huggingface.co/docs/inference-providers/pricing
- [K1] https://docs.cohere.com/docs/rate-limits · [K5] https://docs.cohere.com/docs/compatibility-api
- [K2] https://cohere.com/privacy (updated 2026-05-01) · [K3] https://cohere.com/terms-of-use (updated 2022-09-07)
- [K4] https://cohere.com/client-license-agreement (§2(f); updated 2026-08-27)
- [Z1] https://docs.z.ai/guides/overview/pricing
- [Z2] https://docs.z.ai/legal-agreement/privacy-policy (updated 2025-09-29; includes the API DPA clauses)
- [L1] https://ollama.com/pricing
- [L2] https://docs.ollama.com/api/authentication · [L4] https://docs.ollama.com/cloud
- [L3] https://docs.ollama.com/faq ("How do I disable Ollama's cloud features?")
- [V1] https://vercel.com/docs/ai-gateway/pricing (last_updated 2026-09-08) · [V2] https://vercel.com/docs/ai-gateway/faq (last_updated 2026-09-13)
- [X1] https://docs.ovhcloud.com/de/guides/public-cloud/ai-machine-learning/ai-endpoints-troubleshooting (updated 2026-02-06)
- [R1] Status pages, HTTP 200 on 2026-11-03: https://groqstatus.com, https://status.openrouter.ai, https://www.cloudflarestatus.com, https://aistudio.google.com/status,
  https://status.cohere.com, https://status.sambanova.ai, https://status.cerebras.ai, https://www.vercel-status.com; https://status.mistral.ai 403; https://status.z.ai no answer.
- [P1] `ds_agents_engines.json` (providers, profiles, `rpm_limit`, `locality`)
- [P2] `docs/TRD.md` §Data policy, §Budgets, §Engines
- [P3] `docs/debate/CONSENSUS.md` D6, D11, D16, D17, §3
- [P4] `src/ds_agents/engines/drivers/openai_compat.py` (module docstring: `routed_via` from `x-routed-via`)
- [P5] `docs/research/argus-report-langgraph-telegram-ds-bot.md` (run of 2026-10-25: lines 3-5, 21-23, 223-252)
- [P6] `src/ds_agents/llm.py` (module docstring: retries, `quota_wait_s`, `QuotaExhausted`, quota latch; `_QUOTA_LATCH_S = 60.0`)
