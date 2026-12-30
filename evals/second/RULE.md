# Does a second reader help with scans?

Written on 30 December 2026, before the scans were read.

64 new scans of orders without prices, 16 at each of four levels of damage (1.0, 1.5, 2.0, 2.6). Without prices there are no sums to prove the reading, so today a person has to look at every one of them. Two readers get the same picture: the model, and Indra with its "tiny" weights. An order is released when both agree on the order number, the date and every line, and the agent has no other question.

It helps if

1. no wrong order is released, and
2. at least half of the scans at levels 1.0 and 1.5 are released.

## Added after the first run

The model read all 64 scans correctly, so the second reader never had an error to catch. Two things were added because of that:

- **Planted mistakes** in the model's readings: a wrong digit, a position number or size taken for the quantity, a wrong unit, another article from the same customer's list, a line left out, two quantities swapped, a line entered twice. None may be confirmed.
- **Stricter conditions:** the unit has to match and stand right after the quantity, every printed row needs a line, and an order without an order number or a date is not confirmed.

One condition became looser: look-alike characters in an article number (B and 8) pass when no other number on file is that close. Together these changes took the releases from 29 to 25. The result is therefore measured on scans that were known when the last conditions were written.
