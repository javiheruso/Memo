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
- `cli.py` — `seed`, `run`, `reset`, `eval`, `check-llm`.
- `chat_eval.py` — scripted end-to-end evaluation.
