# Example output

Everything in this folder is **synthetic**. "Example Studio", its game client, labels, counts, dates, fingerprints and the "Why this is special" paragraphs are invented to show the output format. They describe no real company or dataset.

`starfall-client/dream.txt` is the synthetic draft that `scripts/add_dream.py` validated and inserted as the "Why this is special" section at the end of `report.md`.

Rebuild it with `bash examples/build_example.sh`: it makes a synthetic repository (240 invented commits by three invented people, 2020-2024), measures it with the current measure-code and inserts a validated "Why this is special" paragraph.
