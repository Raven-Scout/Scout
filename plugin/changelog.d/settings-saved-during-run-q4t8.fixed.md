- A change you save and commit in `scout-config.yaml` while a run without the write sandbox is going (every Linux run by
  default) is kept. The check after the run used to commit the old version over it. The run's log says that the file
  changed during the run. A change to a script or another protected file, such as the schedule, the event triggers or
  the connector files, is still put back when it is committed during a run. So are the settings after a sandboxed run
  that has no complete record of its commits.
