# yt-knowledge-asset (macOS MVP)

Turn a YouTube link into a reusable **knowledge asset**:
- Timestamped chapter links
- Chinese framework + MECE structured notes
- Default **full retention**: bilingual line-by-line transcript + per-chapter summary

## Why (positioning)

Most tools output a short summary and collapse context.
This project keeps the *spine* (framework + concepts + arguments) and preserves enough original material (timestamped bilingual lines) so you can re-derive meaning later and create atomic notes.

## Requirements (macOS)

- Python 3
- `yt-dlp` (`brew install yt-dlp`)
- Google Chrome (optional, for `--cookies-from-browser chrome`)

## Setup

Install python deps:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install openai
```

Set env:

```bash
export DEEPSEEK_API_KEY="YOUR_KEY"
```

## Run

Default is **full** mode (M2):

```bash
python3 ytcap.py "https://www.youtube.com/watch?v=..." --output-dir ./output
```

Fast mode (M1), skips bilingual transcript:

```bash
python3 ytcap.py "https://www.youtube.com/watch?v=..." --mode fast --output-dir ./output
```

If cookies import fails:

```bash
python3 ytcap.py "https://www.youtube.com/watch?v=..." --no-cookies
```

## Example prompts (for skill marketplaces)

- `Turn this YouTube into my knowledge asset: <URL>`
- `Skim-first MECE outline with timestamps: <URL>`
- `Knowledge asset + 10 atomic notes (timestamp evidence): <URL>`
