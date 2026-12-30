# electron-builder's own, but also for the Electron that ${executable} starts
# (build/after-pack.js): Ubuntu lets only named programs use the user
# namespaces that Chromium's sandbox is made of.
abi <abi/4.0>,
include <tunables/global>

profile "${executable}" "/opt/${sanitizedProductName}/${executable}{,-app}" flags=(unconfined) {
  userns,

  # Site-specific additions and overrides. See local/README for details.
  include if exists <local/${executable}>
}
