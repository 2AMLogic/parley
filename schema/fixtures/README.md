# Failing fixture: a speaker in two splits

Each record under `speaker-in-two-splits/` is well formed on its own. Taken together they break the one rule the
schemas cannot see: speaker `S0001` is assigned to `train` in session `SE0001` and to `dev` in session `SE0002`.

`tests/schema/test_check.py` runs the dataset check on it and expects exactly that problem. Like the example, it
is a validation fixture: every code is invented and every text is a placeholder.
