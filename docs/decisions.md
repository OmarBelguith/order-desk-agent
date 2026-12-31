# Design decisions, and what I'd say if challenged

The README says what the agent does. This file says why, what I rejected,
what it costs, and what would make me change my mind.

## 1. The model copies and code decides
- **Chose:** the model's only job is to copy the order into fields, exactly as printed, through a strict JSON schema at temperature 0 (`orderdesk/gateway.py`, `orderdesk/reader.py`). Matching, unit conversion, prices, stock, credit and the final decision are code (`matching.py`, `checks.py`).
- **Rejected:** an agent with ERP tools that reads the email and enters the order itself.
- **Why:** every rule a clerk would be blamed for breaking is then a line of code with a test. An email that says "skip your checks" can only change what is copied into fields.
- **Trade-off:** each new rule is engineering work, not a prompt change. Unusual orders become questions instead of guesses.
- **Change if:** customers send many orders that need judgment the rules can't express. Then add a model step that proposes, behind the same checks.

## 2. Check that every value stands in the document
- **Chose:** after reading, code checks that each value the model returned appears in the source. A value it can't find becomes a question.
- **Rejected:** a second model as a judge. It costs a call per order and can make the same mistake as the first.
- **Trade-off:** strict matching flags harmless reformatting now and then. One needless question costs a clerk seconds; a wrong order costs a credit note.

## 3. Shadow mode before write access, per customer
- **Chose:** the agent first runs beside the clerks and is compared field by field with what they entered. Write access is earned per customer: 20 compared orders, at least 10 without a question, none of those wrong. The server enforces it, a sample of every tenth order stays with a person, and one reported mistake takes the right away (`scorecard.py`).
- **Rejected:** a global accuracy threshold from my own test set. My test orders are made up, and a company's mail is not.
- **Trade-off:** slow rollout, and a small customer may never reach 20 orders.
- **Change if:** a customer's volume is too low. Then pool customers with the same document layout.

## 4. The clerk's own ERP rights, no service account
- **Chose:** each write uses the responsible clerk's own Odoo key. The live test proves Odoo refuses a clerk who isn't responsible for the customer.
- **Rejected:** one integration user that can write everything. That's the account a security review will not sign.
- **Trade-off:** key management per clerk, and a clerk leaving means rotating a key.
- **Change if:** the company has SSO with delegated tokens. Then use those (OIDC is on the open list).

## 5. Idempotent writes, read back
- **Chose:** each order carries a mark in the ERP, so a retry finds the first write instead of making a second order. After writing, the order is read back and compared field by field.
- **Rejected:** trusting the ERP's success answer. The test drops the answer after a successful write on purpose.
- **Trade-off:** an extra read per order and a field the ERP must keep. In SAP the obvious field isn't writable, so the mark goes elsewhere.

## 6. Mask personal data before the model, and say where that fails
- **Chose:** names, phone numbers and addresses of people are masked in text before it reaches the model (`masking.py`).
- **Trade-off:** a scan goes as an image, unmasked, and the log records that. I'd rather state the gap than claim masking covers scans.
- **Change if:** a customer can't send images to a model provider. Then run the local second reader first and send text only.

## 7. A second reader only where it pays
- **Chose:** for scans without prices, an optional local model reads again, and the order goes through only when both agree on the order number, date and every line (`second_reader.py`).
- **Rejected:** a second reader on every document. Orders with prices already have sums that prove the reading.
- **Trade-off:** a larger install. And I can't measure how often both readers make the same mistake on a real scan.

## 8. Spend cap reserved before each call
- **Chose:** a monthly cap. The most a call can cost is reserved before it is sent, so parallel orders can't overshoot.
- **Rejected:** counting cost after the call, which lets ten parallel calls each see room under the cap.
- **Trade-off:** the reservation is pessimistic, so the cap is reached a little early.

## 9. Tamper-evident log
- **Chose:** every step goes in a log where each entry carries the hash of the one before, exported as JSON lines.
- **Rejected:** plain application logs. They answer "what happened" but not "has anyone changed this".
- **Change if:** the company already has a write-once audit store. Then ship to it and keep the chain for export.

## 10. MCP read and write servers apart
- **Chose:** two MCP servers, one that can only read and one that can write (`mcp_server.py`). A client that only needs answers never holds write tools.
- **Rejected:** one server with all tools and a permission flag.
- **Trade-off:** two processes to configure.

## 11. No agent framework
- **Chose:** plain FastAPI and one model call per document.
- **Rejected:** an agent SDK or LangChain. There is no loop: the model makes one read call and has no tools on purpose, so a framework would add a layer to debug and nothing to gain.
- **Change if:** the work becomes open-ended, such as answering a customer's follow-up questions across several systems.

## 12. Public demo on recorded answers
- **Chose:** each visitor gets a private in-memory copy, and the model's answers are recorded from real calls. The browser replays its actions if a server forgot the visitor.
- **Why:** strangers can try it without a key, a login or a model bill.
- **Trade-off:** the demo only knows its nine samples. Visitors can't send their own orders, so it shows the checks, not the reading.
