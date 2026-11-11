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

## LLM and semantic availability

This session found **no local OpenAI-compatible server** and **no local
embedding model/runtime** (no Ollama, llama.cpp server, sentence-transformers,
torch, or cached model). Therefore the demo uses only:

- the deterministic responder, and
- the deterministic bag-of-tokens embedder.

That embedder is **not** a real semantic model. It ranks memories by shared
tokens, so semantically related paraphrases without shared words are not
retrieved, and function words can create weak extra hits. The demo only claims
token-overlap recall, never real semantic retrieval.

Check local availability non-destructively:

```bash
python -m demo.natural_conversation.cli check-llm
```

If you later start a local server yourself, probe it explicitly (loopback
only; no remote URL is accepted):

```bash
python -m demo.natural_conversation.cli check-llm \
  --base-url http://127.0.0.1:11434/v1 --model <model-id>
```

The demo intentionally pins `MEMO_RESPONDER=deterministic`. The application's
existing `MEMO_RESPONDER=openai_compatible` path remains untouched and is
covered by the normal test suite, including strict JSON validation, source-id
validation, deterministic fallback, and sensitive-topic safeguards.

## Database and embeddings

The demo never uses PostgreSQL. It creates SQLite tables directly with the
application metadata; no Alembic migration and no pgvector embedding backfill
are required. If you choose to reproduce this on a dedicated local PostgreSQL
demo database later, that database would need the normal migrations plus the
existing embedding backfill command before pgvector similarity search returns
anything; that is outside this disposable SQLite demo.

## Files

- `seed.py` — fictional Spanish dataset plus path safety guards.
- `cli.py` — `seed`, `run`, `reset`, `eval`, `check-llm`.
- `chat_eval.py` — scripted end-to-end evaluation.
