- **A budget check that crashes no longer looks like "over budget".** Its runs were skipped as if a cap was reached,
  never tried again, and Health said nothing. The run is still skipped, since Scout runs nothing it couldn't check,
  but the schedule is tried again after the budget back-off (twice at most) and Health turns red
  (`runs.budget_check_failed`).
