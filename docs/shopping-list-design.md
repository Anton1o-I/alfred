# Shopping list: items to buy and a checklist page

Status: designed 2026-12-31, not built. The user chose this simpler version over one that
works out store sizes. Confirm the page (part 2) with them before building.

**Problem.** The list copies amounts from recipes, so it says "2 eggs" and "1 cup
flour", which nobody can buy. It can also only be changed by writing to Alfred, which
is slow in a store.

**Result.** The list names what to buy and puts the recipe's amount in brackets. The shopper
picks the size. A phone page lets them tap items off.

```
Dairy and eggs
  Eggs: 18-pack (need 2)       <- only because the household said "we buy eggs in 18s"
  Butter (need 1 cup)
Meat and seafood
  Chicken thighs: 2 lb
Check you have
  Flour (need 3 cups)
```

Build part 1 first. Each part works without the other.

## Part 1: items to buy

No model and no size table. Code picks one of two ways to show an amount:

| The amount is | Shown as | Examples |
|---|---|---|
| something you can pick up | `Item: amount` | 2 lb chicken thighs, 3 limes, 2 cans of beans, 1 bunch of cilantro |
| a kitchen measure | `Item (need amount)` | 1 cup butter, 2 eggs, 3 cloves of garlic, 1/4 cup cilantro |

"Something you can pick up" means one of these:

- a weight, for meat, seafood and produce
- a plain number, for produce
- a container: can, bunch, head, package, packet, jar, bag, box, bottle, loaf or roll
- any amount with a unit that the user typed, so "2 gallons of milk" stays as said

Everything else is a kitchen measure. An item without an amount shows only its name.

**Sizes the household sets.** "We buy eggs in 18s" is remembered as text and shown from then
on. It is never used for math, so it can't make the list wrong. Migration
`010_usual_sizes.sql` (check the number is still free):

```sql
CREATE TABLE IF NOT EXISTS usual_sizes (
    item TEXT PRIMARY KEY,   -- item_key()
    size TEXT NOT NULL       -- as shown, e.g. "18-pack"
);
```

**Code**

- `quantities.py`: `is_buyable(quantity, unit, section) -> bool`, pure.
- `ShoppingLine` gets `key`, `buy` and `need`. `text` stays the ready-to-show line, so MCP
  clients keep working.
- One line per item, with amounts that don't add up joined: "Onions: 2 (also need 1 cup)".
  Today those are two lines.
- `HouseholdRules.usual_sizes()` and `set_usual_size(item, size)`. An empty size removes it.
- New tool `set_usual_size` in the `shopping-list` skill. Add it to `config/agents.yaml`,
  the MCP server and the skill prompt.
- `pantry_staples` in `config/meals.yaml` gets the usual baking things: brown sugar, vanilla
  extract, baking soda, baking powder, common spices.
- Names show in the plural where a cook would write it. Today the list says "2 egg".

## Part 2: the checklist page

`/shopping` in the chat app: same address, same Tailscale login. No new port, so there is
nothing to register with `expose-app`.

### Behavior

- Grouped by store section, "Check you have" last. Rows are at least 48 px tall and the
  whole row is the tap target.
- A tap means "we have it", whether it was at home or was just bought. The item moves to
  "Done", where another tap brings it back.
- "Done" shows items checked in the last 12 hours.
- Changes from chat, other apps or the other phone show within about 4 seconds.
- **Bad signal.** The tap shows at once and is kept in the phone's storage until the server
  confirms it. The last list is kept too, with "Not connected, 2 changes waiting" on top.
  Opening the page itself still needs a connection.
- The header links between chat and the list.

### API

| Route | Does |
|---|---|
| `GET /shopping` | the page |
| `GET /api/shopping` | `{to_buy: [...], done: [...]}` |
| `PUT /api/shopping/items` | `{item, done}`, returns the same as the GET |

- The PUT sets a state and doesn't flip it, so sending one twice after a bad connection is
  safe, and two people tapping the same item agree.
- It has to be a PUT with JSON. The login comes from Tailscale on every request, so another
  website could otherwise send a plain form in the user's name. Browsers ask permission
  before a cross-site PUT, and this app gives none.
- Item names come from web pages, so the page writes them with `textContent` only.

### Code

- `chat/shopping_page.py`: `shopping_router(shopping, require_member) -> APIRouter` and the
  page. `chat/server.py` is already 510 lines and only includes the router.
- `chat/theme.py`: the colors and fonts, moved out of `server.py` and used by both pages.
- `ShoppingList.set_done(item, done)` matches the item exactly. The existing `check()` guesses
  ("chicken" finds "chicken thigh"), which is right for chat and wrong for a button.
- `ShoppingList.done_since(hours)`.
- `App.shopping`: one `ShoppingList` built in `app.py`, given to both the meals agent and the
  chat app. If meals is off, the page isn't added.
- The page asks for the list every 4 seconds while it is visible. Pushing updates would miss
  changes made by the MCP server, which is a separate process. An answer to a request sent
  before the latest tap is ignored, so a checked item doesn't flicker back.

## Testing

- **Amounts:** a table of cases for `is_buyable` and the finished line, one per row above, plus
  the cookie recipe as a whole.
- **Scenarios:** new conversations in `tests/scenarios/`: the cookies show "Eggs (need 2)", two
  recipes add up to one line, "we buy eggs in 18s" sticks, "2 gallons of milk" stays. Rerun
  `07_meals` and `09_meals_agent` three times. They passed 108 of 108 on 2026-12-31.
- **Page:** 403 without an allowed login, the same PUT twice, a name containing HTML, a
  check in chat showing on the page and the reverse. Screenshots at 390 px, light and dark,
  and one run with the network cut between tap and answer.

## Not included

- Working out how many packages to buy. The 35B was asked about 30 items on 2026-12-31. It knew
  label sizes but not what they hold: 16 cups for a bag of chocolate chips (about 2), and
  1.5 tsp for a bottle of vanilla (about 12).
- A grocery store's API. See the backlog.
- Counting what is left in the kitchen. It only works if someone updates it after each meal.
- Prices, store aisles, or ordering.
- Adding items on the page. Chat does that.
- Opening the page with no connection at all.
- Treating "lime juice" and "lime" as one thing to buy.

## Order of work

1. The two ways to show an amount, one line per item, plurals, staples, and their tests.
2. Usual sizes: migration, tool, prompt, MCP. Scenario runs.
3. `App.shopping`, `set_done`, the routes and their tests.
4. The page and `theme.py`. Screenshots, then a try on both phones.

One commit per step.
