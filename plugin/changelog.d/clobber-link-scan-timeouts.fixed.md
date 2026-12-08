- **The KB read gate's shell pre-filter looks at no more than 128 symbolic links** (`hooks/prefilter.sh`). To see
  whether a run's command names a link (`cat kk/top.md` with `kk -> knowledge-base`), the filter lists the links
  in the run's folder, and with `..` in the command those in every folder above it. bash 3.2 copies that list
  whole for each link it adds, so the cost grew with the square of their number: 4000 links took 3 s, and a few
  thousand more took the filter past the hook's 15 s timeout, which allows the call. Past 128 links the call now
  goes to Python, which resolves the command's own paths instead. The link tests also build their vault in a
  folder of their own, away from the links pytest leaves above `tmp_path`, which had them time out late in CI's
  full run.
