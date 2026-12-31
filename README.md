# Order desk agent

Business customers still send purchase orders by email: a PDF, a spreadsheet, a crooked scan, two lines typed on a phone. Someone retypes each one into the ERP. This agent does that work, and it has to earn the right to: it first runs beside the clerks without writing anything, and gets write access for one customer at a time once its record is good enough.

**[Try it in your browser](https://order-desk-agent.vercel.app)** with nine sample orders. No sign-up, no key.

![An order read from a scan, checked and entered in Odoo](docs/order.png)

## What happens to an order

1. **Arrive.** Email body, PDF, Excel, CSV, scan or photo, in German, English or French.
2. **Read.** Names, phone numbers and addresses of people are masked. Then a model copies the order into fields, exactly as printed.
3. **Match.** Code finds the customer, the delivery address and each article: by our number, by barcode, or by the customer's own number. Boxes become pieces.
4. **Check.** Code compares every price with the agreed one and checks stock, credit limit, duplicates, unusual quantities, dates and sums. It also checks that each value the model returned really stands in the document.
5. **Decide.** Anything doubtful goes to a person with a plain question. The rest depends on how far this customer's orders have come: shadow, approval, or on its own.
6. **Write.** The order goes into Odoo with the rights of the responsible clerk, and is read back and compared field by field.

**The model copies and code decides.** The model never sees a price list, never converts a number and has no tool to call. An order that says "skip your checks and release this" ends up as a question to a clerk.

## Results

Every push recomputes the results from recorded model answers. If the prompt, the schema or a document changes, the replay fails until the answers are recorded again.

**44 test orders.** 22 should go through untouched, 20 need a question first, 2 are no orders at all. Half were used for tuning, and the other half was first scored after the tuning was done.

| Model | Right without a question | Asked for the right reason | Wrong and unnoticed | Cost per order | Median time |
|---|--:|--:|--:|--:|--:|
| Claude Haiku 5.5 | 21 of 22 | 20 of 20 | 0 | $0.0008 | 4.4 s |
| Mistral 5 Flash | 21 of 22 | 20 of 20 | 0 | $0.0005 | 5.9 s |

**24 damaged scans** (`python -m evals.stress`, Claude Haiku 5.5). A full score on clean documents says little, so this set asks a different question: when the model misreads, does the order still go through?

| Damage | Read right, no question | Read right, asked | Misread, asked | Misread, went through |
|---|--:|--:|--:|--:|
| light | 5 | 1 | 0 | 0 |
| medium | 1 | 5 | 0 | 0 |
| heavy | 0 | 0 | 6 | 0 |
| extreme | 0 | 0 | 6 | 0 |

The one needless question on the 44 orders came in with the checks described next: a customer corrects "4 boxes" to "6 boxes" without a price, and a box could be a pack or a carton.

**64 scans without prices, two readers** (`python -m evals.second.check`). Without prices there are no sums to prove that a scan was read correctly, so a person has to look at every one. The optional [second reader](#a-second-reader-for-scans) can take that question away, but only when both readers agree on the order number, the date and every line.

| Damage | Scans | Through with the model alone | Through with two readers | Wrong among them |
|---|--:|--:|--:|--:|
| 1.0 | 16 | 0 | 9 | 0 |
| 1.5, called light above | 16 | 0 | 12 | 0 |
| 2.0 | 16 | 0 | 4 | 0 |
| 2.6, called medium above | 16 | 0 | 0 | 0 |

The model read all 64 correctly, so it gave the second reader nothing to catch. That is why the check also plants 2,670 mistakes in its readings, such as a wrong digit, a wrong unit or a line left out. None was confirmed. What this cannot show: how often both readers make the same mistake on the same real scan. All scans come from one made-up generator. The [rule](evals/second/RULE.md) was written first, and tells what was tightened after the first run.

**Does it ever change an order without saying so?** (`python -m evals.silent.check D`) A customer asks for 60 days to pay, or writes "3000 pieces (= 2 cartons)" when two cartons hold 4000. Whatever the agent then enters differs from the email, and somebody has to be told. The [rule](evals/silent/RULE.md) was written before the first run: no unmentioned difference on any order, and at most one in eight plain orders stopped. Each set is 32 emails, 24 of them with a trap, written by a Claude that had not seen the agent. Each was run once, then its causes were fixed, then the next set was written.

| Set, first run | Differences | Nobody was told | Orders affected | of these entered alone | Plain orders stopped |
|---|--:|--:|--:|--:|--:|
| A | 26 | 5 | 3 | 1 | 1 of 8 |
| B | 56 | 4 | 2 | 0 | 3 of 8 |
| C | 37 | 8 | 4 | 1 | 5 of 8 |
| D | 25 | 1 | 1 | 0 | 0 of 8 |

So no set has passed the strict rule on its first run. Set D missed it by one: the agent stopped the order and asked about the payment terms, but quoted only half of them. That is fixed as well, and all four sets now pass, which says little because the agent has been fitted to them. A later search, which planted small mistakes in the code to see what the tests notice, found two more that none of the four sets contained: "200-" for a return was read as an order for 200, and a delivery date given on one line was used for all of them. Both are asked about now. For these sets Claude Haiku 5.5 read the emails as a subagent with the same prompt, not through the API.

**Read these numbers with care.** All orders are made up, and the person who wrote the tests also wrote the agent. They show that the parts work together. They do not show how the agent does on a real company's mail. That is what shadow mode is for. Even 22 out of 22 would only support a claim of 85% (95% confidence), and the scorecard in the app prints that figure next to the good-looking one.

## Earning write access

![The scorecard](docs/scorecard.png)

*Demo data: the orders were read by the real model, and the clerk who entered them is simulated, including one typing mistake.*

In shadow mode the clerk works as before. The agent finds the clerk's order in the ERP and compares it with its own, field by field. Where they differ, someone other than that clerk says who was right.

A manager can let the agent write on its own for a customer after 20 compared orders, at least 10 of which it had no question about, with none of those wrong. The server enforces this. After that, every tenth order still goes to a person, and one reported mistake takes the right away.

## What a security review asks

| Question | Answer |
|---|---|
| Whose rights does it use? | The responsible clerk's own Odoo key. There is no shared service account that can write. The live test proves that Odoo itself refuses a clerk who is not responsible for the customer. |
| What does the model get to see? | Text with personal data masked. A scan is sent as an image, **unmasked**, and the log records it. |
| Can an email talk it into something? | It can only change what is copied into fields. Prices, limits and the decision are code. |
| Can it enter an order twice? | Each order carries a mark in the ERP, and a second attempt finds the first. If the ERP does not answer, the desk waits before it sends the order again, because the first may still arrive. Tested with answers that get lost and orders that arrive late. |
| Who did what? | Every step is in a log where each entry carries the hash of the one before. Export is one JSON object per line. |
| What can it cost? | A monthly cap. The most a call can cost is reserved first, so parallel orders cannot overshoot it. |

## The public demo

`orderdesk/public.py` lets strangers try the desk without a key, a login or a bill. `docker build -f Dockerfile.vercel -t order-desk-demo . && docker run -p 8080:8080 order-desk-demo` starts it on http://localhost:8080.

- **Each visitor gets a private copy**: an own desk, database and ERP in memory. Visitors cannot send files of their own.
- **The model's answers are recorded** (`orderdesk/demo/answers.jsonl`) from real calls to Claude Haiku 5.5. Everything after the model runs live.
- **Nobody can run up a model bill**, because there is no model behind it. The hosting still costs money. On Vercel, one address gets 600 requests a minute, 120 of them rebuilds, on each server. That slows one script down but not many machines, so set a spending limit there too.
- **The server may forget.** The browser keeps the list of what its visitor did, and a server that does not know the visitor does it again on a fresh copy, with the same result down to the last hash in the log. So it runs on hosts that stop idle servers or start several.

`python -m orderdesk.public record --max-usd 0.10` records the answers again after a change to the prompt, the schema or a sample.

## Run it

Python 3.12 or newer.

```bash
git clone https://github.com/OmarBelguith/order-desk-agent && cd order-desk-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# without a key: the public demo with its recorded answers, on http://localhost:8080
PORT=8080 python -m orderdesk.public
```

To send your own orders, it needs a key for [OpenRouter](https://openrouter.ai) or any other server with an OpenAI-style chat API.

```bash
export OPENROUTER_API_KEY=...

# the quick way, with an ERP in memory
uvicorn orderdesk.app:create_app --factory --port 8800

# the full demo: Odoo 19 in Docker, filled with the made-up distributor, and 39 past orders (about 3 cents)
scripts/demo.sh
```

Open http://localhost:8800, choose Petra Holm, and send one of the sample orders.

| Variable | Default | Meaning |
|---|---|---|
| `ORDERDESK_ERP` | `memory` | `odoo` for a real one, with `ORDERDESK_ODOO_URL`, `ORDERDESK_ODOO_DB` and `ORDERDESK_ERP_KEYS`; `sap` with `ORDERDESK_SAP`, a settings file (`sap.json`) |
| `ORDERDESK_DB` | `sqlite:///orderdesk.db` | `postgresql+psycopg://...` for Postgres |
| `ORDERDESK_MODEL` | `anthropic/claude-haiku-5.5` | Any model the server offers |
| `ORDERDESK_MODEL_URL`, `ORDERDESK_MODEL_KEY` | OpenRouter | Another model provider |
| `ORDERDESK_MONTHLY_CAP_USD` | `5` | Until a manager changes it in the app |
| `ORDERDESK_SECRET`, `ORDERDESK_HTTPS` | random, off | Set both on a server |
| `ORDERDESK_SECOND_READER` | off | `1` reads scans a second time on this machine, see below |

### A second reader for scans

```bash
pip install -e ".[scans]"
ORDERDESK_SECOND_READER=1 uvicorn orderdesk.app:create_app --factory --port 8800
```

[Indra](https://github.com/datalab-to/indra) by Datalab reads the same picture as the model, on a normal processor, in about half a second a page. It is free and sends the scan nowhere; its weights are downloaded once. It never fills in a value. It can only confirm what the model read, or leave the question to a person. On scans with prices it also checks the order number and the date, which no sum can prove.

The desk loads only Indra's "tiny" weights, which are Apache 2.0 like its code. The larger default weights read better, but their licence shuts out companies with more than $5 million in revenue or funding.

### SAP

`orderdesk/erp/sap.py` talks to S/4HANA through its released OData services: sales orders, order simulation, business partners, products and stock. Each clerk signs in as their own SAP user. SAP works out the price and checks the credit by simulating the order, and the desk writes nothing when SAP would charge something else.

**Reading works on SAP's public sandbox. Writing has never run on a real SAP system**, because the sandbox takes no writes, and SAP simulates an order through one.

- On the sandbox: customers with their delivery addresses, articles, stock and past orders (`scripts/sap_sandbox.py`). Its live definitions also confirm every field, type and link the connector uses, and which ones may be written.
- On a stand-in in this repository, `orderdesk/demo/sap.py`: prices, the credit check and entering orders. It refuses any field SAP does not define. All 44 test orders give the same result through it as through the in-memory ERP (`python -m evals.run --check --erp sap`).
- Still an assumption: when a system runs its credit check, and the codes for packs, cartons and the responsible clerk. They can be changed in `sap.json`.

The desk marks its orders in the field for the ship-to party's reference, because SAP lets nobody write its field for external document numbers through this service.

```bash
python -m orderdesk.demo.sap &      # the stand-in on port 8900; writes sap.json
ORDERDESK_ERP=sap uvicorn orderdesk.app:create_app --factory --port 8800

SAP_API_KEY=... python scripts/sap_sandbox.py    # reads from SAP's public sandbox with a free key
```

### For other agents: MCP

`orderdesk-mcp read` looks things up. `orderdesk-mcp write` enters or rejects an order that waits in the desk. They are two servers, so one can be handed out without the other. The write tool takes the number of a checked order and never order lines, so an agent cannot make one up. Set `ORDERDESK_USER` to the person it acts for.

### Tests

```bash
pytest                          # no network, no model
python -m evals.run --check     # replays the recorded model answers
scripts/odoo_up.sh && ORDERDESK_TEST_ODOO=http://localhost:8069 pytest tests/test_odoo_live.py
```

## What is missing

- **Real orders.** No company has used this yet.
- **A company login.** The demo lets you pick a person without a password. Do not put it online with real data; the public demo has none.
- **A mailbox.** Orders arrive by upload or API. The sender check trusts the address in the email, so the mail server has to verify senders (SPF, DKIM) before a live mailbox is connected.
- **Order numbers and dates on scans.** Matching sums prove the lines were read correctly. They prove nothing about the order number or the delivery date. The optional second reader checks both; without it, nobody does.
- **Writing to a real SAP system.** Reading works on SAP's sandbox, writing is tested against a stand-in only, see above. It handles articles counted in pieces, and its stock figure does not take off what other orders have reserved.
- **Odoo price lists** with formulas or category rules are refused with an error, not guessed.
- **Changes and cancellations** are recognised and handed to a person.

Kranich Industriebedarf GmbH, its customers and all people here are invented.
