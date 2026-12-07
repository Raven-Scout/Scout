- **A Gemini CLI run can't read or change the `.env` files Gemini CLI loads** (the vault's, every folder
  above it, `~/.gemini/.env` and `~/.env`), through its file tools or a shell command that names one. Such a
  file could point the next run at another endpoint.
