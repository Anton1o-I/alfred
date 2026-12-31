-- Meals agent: recipes, food rules and the shopping list.
-- Ingredients and steps are JSON because a recipe is always read and written
-- whole, which also keeps each save atomic.

CREATE TABLE IF NOT EXISTS recipes (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    servings    INTEGER,
    minutes     INTEGER,
    ingredients TEXT NOT NULL,
    steps       TEXT NOT NULL,
    source_text TEXT NOT NULL DEFAULT '',
    favorite    INTEGER NOT NULL DEFAULT 0,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A recipe waiting for the user to approve it, one per conversation.
CREATE TABLE IF NOT EXISTS recipe_drafts (
    conversation_id TEXT PRIMARY KEY,
    draft           TEXT NOT NULL,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- person = '' means the whole household.
CREATE TABLE IF NOT EXISTS food_preferences (
    subject TEXT NOT NULL,
    person  TEXT NOT NULL DEFAULT '',
    kind    TEXT NOT NULL,
    PRIMARY KEY (subject, person)
);

-- Household overrides of the starting rules in config/meals.yaml.
CREATE TABLE IF NOT EXISTS serving_rules (
    occasion              TEXT PRIMARY KEY,
    protein_lb_per_person REAL NOT NULL,
    is_minimum            INTEGER NOT NULL,
    default_people        INTEGER
);

-- What this household means by a "glug" or a "handful".
CREATE TABLE IF NOT EXISTS vague_amounts (
    word     TEXT PRIMARY KEY,
    quantity REAL NOT NULL,
    unit     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item       TEXT NOT NULL,
    quantity   REAL,
    unit       TEXT NOT NULL DEFAULT '',
    section    TEXT NOT NULL,
    recipe_id  TEXT,
    checked_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
