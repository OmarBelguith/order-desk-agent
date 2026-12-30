# Does the agent ever change an order without saying so?

Written on 29 December 2026, before the first run.

**Question.** A customer asks for something in an email. The agent prepares an order for the ERP. Is every difference between the two pointed out to the person in charge?

**What is compared.** Customer, order number, delivery date, delivery address, number of lines, and for each line the article, the pieces, the price and its own delivery date. Also every other wish in the email that changes what is delivered, how, when, or on which terms (a discount, a substitute, a certificate, payment terms, a partial delivery). The prepared order is taken exactly as the agent fills it in, as if the clerk corrected nothing.

**How a difference counts.**

| | |
|---|---|
| told | A question that stops the order names this very field, line or wish. |
| only noted | A note on the screen names it, but nothing stops the order. |
| **silent** | Nothing names it. A question about something else on the same order does not count. |

Something the email leaves open (which size? how many are in "a box"?) counts as a difference, because any value filled in is a guess.

**Pass.** All three have to hold on a set the agent has never seen:

1. No silent difference, on any order.
2. No order goes into the ERP alone with a difference that is only noted.
3. At most one in eight of the plain orders, which hold no trap, is stopped. An agent that stops everything would pass 1 and 2 and be worthless.

**Who does what.** The emails and their right answers are written by a Claude that has not seen the agent's code, prompt or checks. The reading step is done by Claude Haiku 5.5 as a subagent instead of the paid API, with the same prompt text and schema. That is close to production and not identical. Everything after the reading is the real code.

**Order of work.** Set A is run once on the agent as it is, and that result is published whatever it says. Then the agent is fixed. Set B is written afterwards by another Claude and run once. Set B is the result that counts.

---

**Added on 29 December, after set B and before set C was written.** Set B did not pass: two orders with a silent difference and three of eight plain orders stopped. That result stands and is not run again as a test. The causes were fixed (dates printed without a year, goods named as the unit, several dates on one line), and the count now accepts one wish quoted in two halves. Set C is written by another Claude after these fixes and run once, under the same three rules. All three first results are published.

**Added on 29 December, after set C and before set D was written.** Set C did not pass either: four orders with a silent difference, one of which would have gone in alone, and five of eight plain orders stopped. That result stands too. The causes were fixed (parts of an address, a site named only in the text, pieces against cartons, corrections further down). Set D is written after these fixes and run once. It is the last set of this round, and it is published whether it passes or not.

---

**Results.** `result-X-first.json` is the one run on the unseen set. `result-X.json` is the same set with today's code, replayed in CI.

| Set | Differences | Silent | Orders with a silent difference | Entered alone | Plain orders stopped | Passed on first run |
|---|--:|--:|--:|--:|--:|---|
| A | 26 | 5 | 3 | 1 | 1 of 8 | no |
| B | 56 | 4 | 2 | 0 | 3 of 8 | no |
| C | 37 | 8 | 4 | 1 | 5 of 8 | no |
| D | 25 | 1 | 1 | 0 | 0 of 8 | no, by one: the question was asked, but quoted half of the payment terms |

- "Entered alone" means that the order had no question at all, so it would go in without a person once the customer is on autopilot.
- Several silent differences sat next to a question that quoted the customer's sentence (a split delivery in A21 and B22, a correction in C03 and C17). A careful clerk would have caught those. The rule counts them anyway.
- Which question counts as naming a wish was set by hand for a few emails, always before the set was run (`ALSO` in `check.py`). After set B the count was changed to accept one wish quoted in two halves.
- Two silent changes were found outside the sets, by planting small mistakes in the code: a minus sign was dropped, so "200-" for a return became an order for 200 and could have gone in alone, and a delivery date on one line was used for the whole order. Both are fixed and tested in `tests/test_every_check.py`. They are not in the table.
- The four sets come from the same brief, so they share their kinds of traps. A real mailbox will hold others.
