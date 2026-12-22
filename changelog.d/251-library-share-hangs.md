- **A library folder on a network share that stops answering no longer
  freezes Kotoba**: everything Kotoba does in the folder now has a time limit.
  When the share hangs (Wi-Fi gone, NAS asleep) or has dropped, Rescan says
  "The library folder … isn't answering (network share?)" instead of hanging
  or showing "Internal Server Error". The rest of Kotoba keeps working, it
  starts without waiting for the folder, and the library page says the folder
  isn't answering. Kotoba syncs it again as soon as it answers. (#251)
