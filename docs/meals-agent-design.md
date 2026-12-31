# Meals agent: design

Status: stage 1 is built (2026-12-30). Stages 2 to 4 are not.

## What it does

One agent, `meals`, that remembers the household's recipes and food
preferences, plans the week's dinners from them, and turns the plan into a
shopping list. You talk to it through the chat page; email works too, because
both go through the same orchestrator.

| You say | It does |
|---|---|
| "Save this: couple pounds of chicken, glug of oil…" | Turns it into a structured recipe, shows its estimates, saves when you agree |
| A photo of a handwritten card | Reads it, shows the text to check, then does the same |
| "Make the stew for a party of 12" | Scales it by your protein rule |
| "Send the stew to Sam" | Shows the email, sends when you confirm |
| "We loved the lemon chicken" | Marks it a favorite |
| "I'm allergic to walnuts", "no fish on weeknights" | Remembers it for every future plan |
| "Plan dinners for next week" | Drafts a week, with a reason for each pick |
| "Swap Thursday for something quick" | Changes that night only |
| "Looks good" | Locks the plan and builds the shopping list |
| "Add milk", "got the eggs", "what do we need?" | Edits or shows the list |
| "What's for dinner?" | Reads the active plan |

## What is remembered

The chat conversation is still forgotten when the tab closes. Recipes,
favorites, preferences, plans and the shopping list are saved in SQLite, so
they survive restarts and are shared by everyone using Alfred.

Favorites come from two signals: what you say you liked, and what you
actually cook. Each recipe tracks its last-cooked date and times cooked,
computed from past plans.

The chat has one shared login, so Alfred can't tell who is typing. A
preference belongs to a person only if the message names them ("Sam hates
olives"). Otherwise it applies to the household.

## How planning works

Code enforces the rules and the model makes the choices.

1. Code collects saved recipes and removes any that conflict with an allergy
   or an "avoid", or were cooked within the no-repeat window.
2. Code marks busy evenings from the family calendar and sets a time limit
   for those nights.
3. The model gets up to 25 numbered candidates and picks one per night, with
   a short reason.
4. Code checks the answer: real recipe, no duplicates, time limit met. A bad
   pick is replaced with the best-ranked valid candidate.
5. The week is saved as a draft. Nothing reaches the shopping list until you
   approve it.

With few saved recipes, the model also proposes new dishes. They are labeled
"new idea" and have no ingredients until you accept one and it is saved as a
recipe.

**Allergy limit.** The filter matches ingredient names. It will catch
"walnuts" but can miss an allergen inside a product, such as nuts in a
store-bought pesto. New ideas are checked the same way once they have
ingredients. Alfred should say this when an allergy is first saved. Treat the
filter as a helper and keep reading labels.

## How the shopping list works

The model reads each ingredient line once, when the recipe is saved, and
splits it into quantity, unit, item and store section. After that the list is
plain arithmetic, so the same plan always gives the same list.

- Quantities scale to the servings planned.
- Matching items merge: 1 cup + 8 tbsp of milk becomes 1.5 cups.
- Units that can't be converted stay on separate lines ("2 onions", "1 cup
  onion"). Nothing is dropped or guessed.
- Pantry staples (salt, oil) go under "check you have".
- Rebuilding after a plan change replaces plan items only. Things you added
  by hand and things already checked off stay.

## Turning your input into a recipe

Typed recipes work today. Photos and links are stage 2.

Typed text, photos and links all become the same draft. Nothing is saved
until you've seen the draft and agreed.

**Vague amounts.** Each ingredient keeps your original words next to the
structured amount, and guesses are marked:

```
Chicken Tacos (serves 4, estimated)
  2 lb    chicken thighs   "couple pounds"
  2 tbsp  olive oil        "a good glug", estimated
  1 tsp   cumin            "some", estimated
Reply "save", or tell me what to change.
```

Common phrases come from a fixed table in code (couple = 2, glug = 2 tbsp,
handful = 1/4 cup herbs, pinch = 1/16 tsp). The model handles the rest. When
you correct an amount, Alfred remembers your version: if your "glug" is 1
tbsp, the next recipe uses that.

The table is needed. In a test with `local-default`, "couple pounds" came
back as 1.5 lb in two runs out of two, and the cooking steps were dropped both
times. So steps are copied from your text by code, and a draft with missing
steps or ingredient lines is flagged.

**Photos.** The chat page gets an attach button that opens the phone camera.
A vision model transcribes the card, and unreadable words are shown as [?] so
you can fill them in instead of getting a guess. The transcription then
follows the typed-text path. The photo is kept with the recipe, with location
data removed, because the card itself is worth keeping.

The photo goes to OpenAI through `llm-gateway`, because this will be rare and
accuracy matters more than cost. That sends the picture of the card outside
the house. In a test, a made-up card in a handwriting font with a stain, a
tilt and blur was read with every amount correct in 2.7 seconds, for $0.0035.
Real handwriting is untested, so stage 2 starts with a few of the real cards.
The model needs `max_completion_tokens`; `LiteLLMClient.complete` sends
`max_tokens`, which it rejects.

**Links.** The page's embedded recipe data is read with the `recipe-scrapers`
library, without the model. If a page has none, Alfred asks you to paste the
text. The fetcher accepts only public http(s) addresses, re-checked on every
redirect, with size and time limits. Otherwise a link could make Alfred
request something on the home network.

## Serving sizes

A recipe's own "serves 6" is kept, but your rules decide how much to make:

| Occasion | Protein per person |
|---|---|
| Home (default) | 0.33 lb |
| Party or gathering | at least 0.5 lb |

Protein ingredients are tagged when a recipe is saved. Code then works out
the multiplier. The stew has 2.5 lb of chicken and says it serves 6:

- Home for 4: 1.3 lb needed, so make about half the recipe.
- Party for 12: at least 6 lb needed, so make 2.4 times the recipe.

For a party, the larger of the protein amount and the plain headcount amount
wins. Weights mean raw, as bought. Recipes with no protein, or with protein
in pieces instead of weight, scale by headcount. Bone-in cuts are flagged
because they yield less. Rules are saved preferences, so "make parties 0.6"
changes them, and new occasions can be added.

## Sending recipes to family

"Send the stew to Sam" shows the recipient and the email, and sends only
after you confirm. It goes out through Alfred's existing email.

People are saved as contacts the first time you give an address. Addresses
live in the database, never in the repo. Alfred sends only to saved contacts.

## Structure

The tools live in an MCP server, and Alfred is one of its users.

```
Alfred chat / email ── meals workflow ──┐
                                        ├── meals MCP tools ── SQLite
Claude Code, Claude Desktop, others ────┘
```

Alfred's workflow calls the tools through FastMCP's in-process client, so
there is one definition of each tool and no extra service to keep running.
Other apps connect by running `alfred meals-mcp`. `fastmcp` is already
installed.

| Tool | Changes data |
|---|---|
| `interpret_recipe(text)`, `read_recipe_photo(image)`, `import_recipe(url)` | no, return a draft |
| `save_recipe`, `update_recipe`, `set_favorite` | yes |
| `find_recipes`, `get_recipe`, `scale_recipe(id, people, occasion)` | no |
| `set_preference`, `list_preferences` | set only |
| `draft_plan`, `update_plan`, `approve_plan`, `get_plan` | yes, except get |
| `add_items`, `check_items`, `remove_items`, `get_shopping_list` | yes, except get |

Sending email is deliberately not an MCP tool. Any connected app could then
email your family without the confirm step. It stays in Alfred.

The workflow keeps the tasks agent's shape: LangGraph with typed Pydantic AI
specialists on `local-default`. Code decides which tool runs, not the model.

```
src/alfred/agents/meals/
    agent.py          wrapper + tracing span
    workflow.py       graph, and one handler per action
    mcp_server.py     tool definitions over the modules below
    interpret.py      words to draft; checks on what the model returns
    llm.py            typed calls to the local model
    recipes.py        saved recipes, drafts
    household.py      preferences, serving rules, vague words, allergy check
    shopping.py       the shopping list
    servings.py       pure: multiplier
    quantities.py     pure: read, convert, merge, format amounts
    schemas.py  outcomes.py  replies.py
src/alfred/prompts/prompts/meals.*.yaml
src/scaffold/storage/migrations/006_meals.sql
config/meals.yaml     starting serving rules, pantry staples

Later: photos.py, importer.py, sharing.py (stage 2), planning.py (stage 3)
```

Things the local model got wrong in testing, and the code that covers them:

- It called made-up tools in the default output mode (8 failures in 8), so
  replies are constrained to a schema with every field mandatory.
- It edited ingredients nobody mentioned, so a change is applied only if its
  words appear in the request.
- It dropped steps or a second ingredient on one line, so code compares the
  draft with the original text and recovers or reports what's missing.
- It read "we're out of paper towels" as bought, so that wording always adds.

### Tables

| Table | Holds |
|---|---|
| `recipes` | title, servings, minutes, ingredients and steps (JSON), original text, favorite |
| `recipe_drafts` | the recipe each conversation is waiting to approve, for up to a day |
| `food_preferences` | allergy / avoid / dislike / like, subject, optional person |
| `serving_rules` | occasion, protein per person, minimum or target, usual number of people |
| `vague_amounts` | your meaning for a word like "glug" |
| `shopping_items` | item, quantity, unit, section, recipe it came from, checked time |

Later stages add photos, contacts, and meal plans.

### Changes outside the agent

- `config/agents.yaml`: `meals` already exists but is disabled. Enable it and
  sharpen its description (see Routing).
- `config/notifications.yaml`: display name and tagline for email replies.
- `src/alfred/app.py`: register the agent.
- `src/alfred/chat/progress.py`: status lines such as "Choosing dinners…".
- `src/alfred/chat/`: attach button and an image upload route with type and
  size limits.
- `.gitignore`: add `data/recipe_photos/` before any photo is stored. It is not
  ignored today and the repo is public.
- Orchestrator: pass the newest message to agents separately from the
  transcript. Today they get one combined string, and a pasted recipe should
  be read without the earlier conversation mixed in.

## Routing

Tested with 31 phrases, three runs each, on the live local router with
`meals` next to the existing agents: 29 right every time. All 8 chore and
calendar phrases stayed where they belong, including "add a chore to do the
grocery shopping" and "schedule dinner with Sam".

The two misses are for features that don't exist yet. "Email the stew to my
mom" is refused (stage 2) and "put taco night on Friday" goes to the calendar
(stage 3).

## Other capabilities worth having

In the order I'd build them:

1. **Thaw and prep reminders.** The 7pm briefing already looks at tomorrow.
   It could add "Tomorrow is salmon, move it to the fridge tonight."
2. **A tap-to-check list page.** Chat is awkward one-handed in a store. A
   `/list` page on the same server, behind the same login, with big
   checkboxes that both phones share.
3. **Use-it-up.** "I have half a cabbage and some chicken" ranks saved
   recipes by how much they use, then lists what's missing.
4. **Planned leftovers.** Double a Sunday recipe, fill Tuesday with it, and
   buy ingredients once.
5. **Forgotten favorites.** Point out a favorite nobody has cooked in two
   months when drafting the week.

## Build order

Each stage is usable alone and is its own commit.

1. Built: MCP server, typed recipes with vague amounts, favorites, preferences,
   serving rules, shopping list.
2. Photos, links and sending to family.
3. Weekly plan: draft, change, approve, build the list.
4. Dinner line and prep reminder in the briefings, plus the `/list` page.

## Testing

- Unit: serving multipliers, vague-amount table, unit conversion and merging, scaling, allergy filter, plan
  validation, address checks on links (private ranges, redirects).
- Simulation: `tests/scenarios/07_meals.yaml` against the local model,
  including follow-ups ("swap Thursday") and messy pasted recipes.
- MCP: the same calls through the in-process client and a separate process
  give the same result, and no send tool is exposed.
- Photos: real cards, scored on amounts read correctly. Cards stay out of the
  public repo.
- Routing: the phrases above become a repeatable check, since a fourth agent
  affects the other three.

## Not included

Grocery store ordering, prices, nutrition tracking, photos of finished dishes, breakfast
and lunch plans, and automatic use of a cloud model. If local plans turn out
poor, I'd improve the candidates and prompt first and ask before changing
models.

## Decisions made (2026-12-30)

1. Dinners stay off the family calendar. They show up in chat and the
   briefings.
2. Alfred drafts the week in the Sunday 6pm preview email. You approve or
   change it in chat.
3. Alfred plans dinners Monday to Friday. Weekends stay open.
4. Scaling changes the whole recipe together, so the seasoning stays
   balanced.
5. Photos are read by OpenAI.
6. Recipes can be emailed to anyone saved as a contact, after you confirm.
