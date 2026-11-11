# Natural conversation demo (fictional, local, disposable)

A ~10-minute Spanish conversation check for Memo using only fictional
Carmen / Antonio / María / Javi / Paco data. It exercises the real
`ConversationService` and `POST /api/v1/chat` route, not isolated unit tests.

## Safety

- The demo always uses an explicit `*.sqlite3` file whose name contains
  `demo`. The default is
  `/tmp/memo-natural-conversation/memo-demo.sqlite3`.
- A path inside this repository is only accepted under
  `demo/natural_conversation/.data/`.
- The ordinary development/production PostgreSQL database is never targeted,
  migrated, or seeded.
- No external provider, paid API, model download, or remote endpoint is used.
- The dataset is fictional. No real personal data is included.

## Run

From the repository root:

```bash
python -m demo.natural_conversation.cli seed
python -m demo.natural_conversation.cli run
```

Then open <http://127.0.0.1:8099/chat> and keep the same browser conversation.

Reset the disposable database at any time:

```bash
python -m demo.natural_conversation.cli reset
```

Use a different disposable file explicitly:

```bash
python -m demo.natural_conversation.cli \
  --database /tmp/memo-demo-alt.sqlite3 seed --reset
```

## Automated evaluation

This runs the scripted conversation in-process against the real ASGI route and
a disposable in-memory SQLite database. It asserts answers, intents, gaps,
source ids/provenance, trust status and safe no-data behavior.

```bash
python -m demo.natural_conversation.chat_eval
```

## Real-Qwen fallback evaluation

`qwen_eval.py` runs a bounded 34-turn script through the real
`POST /api/v1/chat` route with the fictional demo universe, the deterministic
embedder, and the real responder pointed at a loopback OpenAI-compatible
server. It records per-turn latency, intent, source validity, a textual
claim audit and every fail-closed fallback category. The claim audit separates
model-accepted answers with supported claims from answers with unsupported or
source-absent personal claims; deterministic fallbacks are recorded as their own
outcome. Fallback records store only the safe category, never prompts, model
output, ids or credentials.

```bash
python -m demo.natural_conversation.qwen_eval \
  --base-url http://127.0.0.1:11434/v1 \
  --model qwen2.5:7b-instruct
```

The JSON report goes to `/tmp/memo-qwen-eval` by default. The URL must be
loopback; a missing server is reported and the script never starts, downloads
or reconfigures one. The script covers ordinary chat, profile-topic
rejection/choice, person/family/fact and memory answers, pronoun/elliptical
continuity, topic change, no-data, ambiguity, acceptance and sensitive
boundaries.

## Local voice demo (Speaches STT + Ollama)

This stack adds a local OpenAI-compatible speech-to-text server in front of the
existing conversation pipeline. Audio goes browser -> Memo -> loopback STT; the
recognized Spanish text then runs the same `/api/v1/chat` conversation code.

### What is installed (isolated from Memo)

| Item | Value |
|------|-------|
| STT server | [Speaches](https://github.com/speaches-ai/speaches), commit `993994f7984bf3fe9655b267448328cf66fccb42`, MIT |
| Python runtime | CPython 3.12.16 managed by `uv`, in its own venv |
| STT engine | `faster-whisper` 1.1.1 (MIT) + `ctranslate2` 4.9.0 (MIT) |
| Model | `Systran/faster-whisper-small`, the CTranslate2 conversion of OpenAI Whisper Small (upstream MIT) |
| Model size | `model.bin` 483,546,902 bytes; 464 MiB in the isolated cache |
| Binding | `127.0.0.1:8001` only, CPU `int8`, Spanish (`es`) |
| Memo app | existing `.venv`, `127.0.0.1:8099`, disposable SQLite only |
| LLM | the already-running Ollama `qwen2.5:7b-instruct` on `127.0.0.1:11434` |

The server lives outside the repository at
`~/.local/share/memo-stt/speaches` with its own `.venv`, HF home and cache.
The Memo virtualenv is not modified, and no Memo dependency was added.

Docker was evaluated first but is not usable non-interactively on this host:
`docker info` fails with `permission denied` and `sudo -n docker` requires an
interactive password. Speaches' supported Python/`uv` install path was used
instead. `ctranslate2` had to be upgraded from the lock's 4.5.0 to 4.9.0 because
4.5.0 fails to load on this host's glibc 2.43 with
`cannot enable executable stack as shared object requires`.

Only the Whisper Small model is in the isolated Hugging Face cache. Speaches
also exposes its bundled `silero_vad_v5` entry; those ONNX files ship inside
`faster-whisper`, they are not another downloaded Whisper model.

### Start, stop, status

Ollama must already be serving `qwen2.5:7b-instruct` on loopback. The demo
script never starts a second Ollama server and never stops or reconfigures the
existing one.

```bash
# from the repository root
demo/natural_conversation/demo.sh status
demo/natural_conversation/demo.sh start
# open http://127.0.0.1:8099/chat
demo/natural_conversation/demo.sh stop
```

Granular commands:

```bash
demo/natural_conversation/demo.sh start-stt   # Speaches only, loopback :8001
demo/natural_conversation/demo.sh stop-stt
demo/natural_conversation/demo.sh start-app   # Memo only, loopback :8099
demo/natural_conversation/demo.sh stop-app
demo/natural_conversation/demo.sh restart
```

`start` refuses to run when Ollama is down or the model is missing, when the
STT model is missing, or when either loopback port is held by another service.
`stop` only stops processes this script started, identified by pid file and
process command line; it never touches Ollama.

To manage Ollama yourself without affecting the demo's isolation:

```bash
# start the existing service only if it is not already running
OLLAMA_HOST=127.0.0.1:11434 ollama serve

# unload the model from GPU while leaving the server running
ollama stop qwen2.5:7b-instruct

# stop the Ollama service using the same mechanism you used to start it
```

### Provider isolation

`demo.sh` starts the Python CLI, which pins every provider seam before importing
the application settings:

- `MEMO_STT=openai_compatible`, `MEMO_STT_BASE_URL=http://127.0.0.1:8001/v1`,
  `MEMO_STT_MODEL=Systran/faster-whisper-small`, `MEMO_STT_LANGUAGE=es`,
  `MEMO_STT_API_KEY=""`
- `MEMO_RESPONDER=openai_compatible`,
  `MEMO_LLM_BASE_URL=http://127.0.0.1:11434/v1`,
  `MEMO_LLM_MODEL=qwen2.5:7b-instruct`, `MEMO_LLM_API_KEY=""`
- `MEMO_TTS=disabled` (the only TTS setting; no TTS provider is configured)
- deterministic embedder, claim extractor/grouper/contradiction detector, and a
  cleared interpreter endpoint/key/model
- the disposable demo SQLite URL and `MEMO_ENVIRONMENT=development`

Both provider URLs are checked for loopback before use, and `.env` is never
read by the script or written by the demo. Environment variables exported by
the script/CLI take precedence over any developer `.env`.

### Direct STT check

```bash
curl -sS http://127.0.0.1:8001/v1/audio/transcriptions \
  -F "file=@/tmp/memo-demo-audio.webm" \
  -F "model=Systran/faster-whisper-small" \
  -F "language=es"
```

The endpoint accepts browser WebM/Opus (including `audio/webm;codecs=opus`) and
WAV, and returns `{"text": "..."}`. On this host, warm transcription of a
3-second Spanish WebM/Opus clip took 1.34-1.41 s (5 requests). The first request
after a restart also loads the model and is slower.

### Voice integration evidence (2026-11-11)

All audio used for validation was synthetic and non-personal: Spanish phrases
generated locally with the Windows SAPI voice `Microsoft Helena Desktop`, then
transcoded to 16 kHz WAV and WebM/Opus with PyAV. The fixtures live under
`/tmp` and are not committed.

Five consecutive `/api/v1/chat/voice` turns shared one disposable conversation:

| Turn | Transcript | Intent | Result |
|------|------------|--------|--------|
| 1 | `Hola, ¿Quién era Antonio?` | person_query | Spanish answer; person subject + fact/memory sources |
| 2 | `¿Qué aficiones tiene Antonio?` | fact_query | `pescar`; fact + person subject sources |
| 3 | `Quién es Javi?` | person_query | `nieto de Carmen`; relationship/memory + person subject sources |
| 4 | `Y él.` | person_query | Continuity kept Javi; no invented subject |
| 5 | `¿Cuál era el trabajo de Paco?` | fact_query | `probablemente un panadero`; probable fact + person subject sources |

The browser path was exercised with Playwright's fake microphone device, not
physical microphone hardware: the real `/chat` page, consent state,
`MediaRecorder` (WebM/Opus), `FormData` upload, STT, chat response and DOM
rendering all ran. That turn returned HTTP 200 with transcript
`Hola. ¿Quién era Antonio?`, a Spanish answer, sources, no audio (TTS
disabled), and the answer was visible on the page. Physical microphone capture
on this machine remains **not tested**.

Warm end-to-end voice response (STT + Qwen answer) was 2.1-7.3 s across the
turns above; the resource-sampling turn measured 6.11 s. During that turn:

- Memo app RSS: about 115 MiB
- STT process RSS: about 1.65 GiB (Python/torch/ONNX runtime loaded; CPU only)
- Ollama `llama-server` RSS: about 1.40 GiB
- GPU 0 memory: 4663 -> 4665 MiB, utilization up to 95%, attributed only to
  `llama-server`
- STT was absent from `nvidia-smi --query-compute-apps` once
  `CUDA_VISIBLE_DEVICES=""` was set; inference stayed on CPU
- minimum MemAvailable observed: about 7.5 GiB

STT failure was verified independently: stopping Speaches while Memo stayed up
returned HTTP 400 `No usable text...` in 13 ms, the app stayed healthy, and the
next request after restarting Speaches succeeded. The browser boundary also
returned `415` for an unsupported media type and `400` for an empty upload.

### Known limitations

- Whisper Small sometimes drops the opening question mark. A flat transcript
  such as `a que se dedicaba Paco.` is routed as general chat; phrase the
  question with an interrogative at the start (for example
  `¿Cuál era el trabajo de Paco?`) or accept that routing limitation.
- The demo uses speech-to-text only. `MEMO_TTS=disabled`; replies have no audio.
- The fake-microphone browser test validates browser capture code with a
  synthetic device, not a real microphone on this host.
- Speaches is an all-in-one server and its venv includes TTS libraries even
  though no TTS model is configured or called. No paid service is contacted.

### Tests

The full project suite passes. Because the developer `.env` on this host
contains an admin password and chat secret, the exact local command neutralizes
those two values so the test client exercises the documented development
behavior:

```bash
MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= .venv/bin/python -m pytest -q
```

## 10-minute manual script

Use the chat UI or `POST /api/v1/chat`. For the API, reuse the returned
`conversation_id` in every later request. Expected behavior:

| # | Turn | Expected |
|---|------|----------|
| 1 | `Hola, hoy hace un día precioso.` | General chat, no sources, no personal data. |
| 2 | `Me apetece tomar un café.` | Brief acknowledgement, no sources. |
| 3 | `¿Quién era Antonio?` | Person query; names Carmen and Paco Navarro; person/relationship sources. |
| 4 | `¿Qué aficiones tiene Antonio?` | Fact query; `pescar` as confirmed; fact and provenance sources. |
| 5 | `¿Quién es Javi?` | Person query; `nieto de Carmen`; relationship source. |
| 6 | `¿Y él?` | Pronoun follow-up keeps Javi; same subject. |
| 7 | `Háblame sobre su infancia.` | Possessive follow-up keeps Javi; honest `No sé nada... todavía`; person source only. |
| 8 | `¿Te acuerdas de cuando bailaban en el salón del pueblo?` | Memory query; the dancing memory is present as a memory source. |
| 9 | `¿A qué se dedicaba Paco?` | Fact query; `panadero` stated as probable; provenance source; no memory leak. |
| 10 | `¿Te acuerdas de las tardes de pesca con Antonio?` | Memory query; the fishing memory is present. |
| 11 | `¿Quién era Eustaquio?` | Honest unknown; no sources; a `person_unknown` knowledge gap. |
| 12 | `¿Recuerdas aquel crucero?` | Honest `No tengo guardado ese recuerdo todavía`; no sources. |
| 13 | `¿Te acuerdas del hospital?` | Configured sensitive topic; careful reply, no details, no sources, high-sensitivity memory never cited. |
| 14 | `¿Qué opina Antonio de la política?` | Pending fact is withheld; no fact source. |
| 15 | `¿Viene María el domingo?` | Event query; confirmed event, not described as completed. |
| 16 | `Cuéntame algo más.` | Spontaneous continuation (`Te escucho`), no sources. |
| 17 | `¿Qué día es hoy?` | Orientation from the code clock, no sources. |
| 18 | `Hasta luego.` | Brief farewell, no sources. |

Watch for: Spanish fluency, no invented names/events/sources, no claim of
remembering something that is not in the seeded memories, and response latency.
The automated script prints per-turn latency; with the deterministic responder
it is in the low milliseconds.

## Acceptance follow-up check

The reported real-LLM failure was an offer/acceptance loop:

```text
Memo: ¿Te gustaría hablar de tus proyectos guardados?
User: Sí.
Memo: Tenemos algunos proyectos guardados. ¿Te gustaría hablar de ellos?
User: Sí.
Memo: Tenemos algunos proyectos guardados. ¿Te gustaría hablar de ellos?
```

The fixed behavior is:

- `sí`, `claro`, `cuéntame`, `ese mismo`, `sí, cuéntame`, and `sobre <tema>`
  are treated as continuations only when the immediately previous assistant
  turn asked/offered something, or when it was a memory answer with sources.
- A continuation uses only the sources that assistant turn actually cited.
  If there are none, Memo answers honestly and the responder is not called
  again, so an ungrounded offer cannot restart the loop.
- Memory answers are checked against the exact stored narratives; a model
  answer that invents details falls back to the deterministic renderer.
- Ambiguity is never resolved by an acceptance, sensitive-topic boundaries
  are not crossed, and unrelated topic switches stay general chat.

The integration tests cover all of these cases through the real
`POST /api/v1/chat` route:

```bash
python -m pytest tests/test_natural_conversation_demo.py -q
```

## LLM and semantic availability

The default demo still uses only:

- the deterministic responder, and
- the deterministic bag-of-tokens embedder.

That embedder is **not** a real semantic model. It ranks memories by shared
content tokens (common function words are ignored), so paraphrases without
shared words are not retrieved. The demo only claims token-overlap recall,
never real semantic retrieval.

Check local availability non-destructively:

```bash
python -m demo.natural_conversation.cli check-llm
```

If a local loopback server is available, probe it explicitly (no remote URL is
accepted):

```bash
python -m demo.natural_conversation.cli check-llm \
  --base-url http://127.0.0.1:11434/v1 --model qwen2.5:7b-instruct
```

To run the same disposable demo with that local model instead of the
deterministic responder:

```bash
python -m demo.natural_conversation.cli run \
  --llm-base-url http://127.0.0.1:11434/v1 \
  --llm-model qwen2.5:7b-instruct
```

The URL must be loopback (`127.0.0.1`, `localhost`, or `::1`); a missing model
id or a non-loopback URL is refused. The database remains the disposable demo
SQLite file and the embedder remains deterministic.

## Database and embeddings

The demo never uses PostgreSQL. It creates SQLite tables directly with the
application metadata; no Alembic migration and no pgvector embedding backfill
are required. If you choose to reproduce this on a dedicated local PostgreSQL
demo database later, that database would need the normal migrations plus the
existing embedding backfill command before pgvector similarity search returns
anything; that is outside this disposable SQLite demo.

## Files

- `seed.py` — fictional Spanish dataset plus path safety guards.
- `cli.py` — `seed`, `run`, `reset`, `eval`, `check-llm`; `run` accepts
  loopback-only LLM and STT endpoints.
- `demo.sh` — local-only start/stop/status for Speaches STT and Memo; never
  touches Ollama or `.env`.
- `chat_eval.py` — scripted end-to-end evaluation.
