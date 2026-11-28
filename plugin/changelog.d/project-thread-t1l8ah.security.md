- **A Gemini CLI run can't write the `.env` files Gemini CLI loads** (`engine/scout/agent_runtimes/gemini.py`).
  Gemini CLI reads a `.env` from the vault, every folder above it and the home folder, and one there can send
  its requests to another endpoint. Its sandbox paths protect them all; Claude Code's profile is unchanged.
