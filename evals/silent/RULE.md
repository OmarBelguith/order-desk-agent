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
