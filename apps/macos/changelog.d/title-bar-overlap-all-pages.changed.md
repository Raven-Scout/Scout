- **The check that keeps the window's top out from under the title bar now covers every page**
  (`ScoutTests/Shell/MainWindowFitsWindowTests.swift`). It opens the real window with "Scout X is ready"
  above each page: Health, Changes and Knowledge Base joined Today, Sessions, Action Items, Schedules and
  Lab. It also checks that a full-height line in the sidebar can't push the window's top up, which is why
  only the page column needs the guard from 0.18.31.
