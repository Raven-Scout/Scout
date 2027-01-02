- **New vaults get three weekday consolidations, not four** (`engine/scout/defaults/schedule.yaml`). The 11:00 one
  (`morning-consolidation`) is gone; 13:00, 17:00 and 19:00 stay. What happens in the late morning is now picked up at
  13:00. A vault that already has a schedule keeps it as it is.
