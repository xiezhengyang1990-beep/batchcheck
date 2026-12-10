# Fictional examples only

Run `python3 -B demo.py --format csv` or `python3 -B demo.py --format jsonl` from the package root. The demo generates temporary, made-up data with an ephemeral DEMO trust tag. No live exports, receipts or keys are included.

CSV plan rows carry the same batch/source identity next to each item and input reference. JSONL plan lines are group envelopes: a queue has a run ID, a producer and a list of tasks. JSONL attempt lines carry a job and its history. Both support an explicit successful empty result. Run the synthetic tests for intact, tail-cut, wrong-batch, wrong-source and mixed-log cases.
