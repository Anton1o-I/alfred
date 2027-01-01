-- 0 now means "no preference": how often the chore is due sets the pace.
-- Every chore was saved with the old default of 3, asked for or not.

UPDATE chores SET shame_after_days = 0 WHERE shame_after_days = 3;
