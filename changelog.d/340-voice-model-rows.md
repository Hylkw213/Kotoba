- **Voice models are managed where you choose a voice**: Settings no
  longer has a "Voice models" section. In the Prepare dialog (and in
  Settings' voice per language) each model in the list has one small
  action after Listen: download it (its size in the tooltip, progress and
  cancel right in the row), or delete a downloaded one with the trash
  button (it asks first, and won't delete a model that is in use). A model
  this computer can't run is shown dimmed with the reason. (#340)
- **No on/off for voice models**: a downloaded model can simply be used.
  Its engine starts by itself when something needs it (preparing a book,
  Listen, reading) and stops after 10 minutes without use, so it only
  takes memory while it works. Kokoro is always on. (#340)
