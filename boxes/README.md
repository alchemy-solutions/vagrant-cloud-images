# Vagrant box catalogs

Each `*.json` file is a [Vagrant box metadata](https://developer.hashicorp.com/vagrant/docs/boxes/format#box-metadata) catalog for one box name.

## Consumer `box_url` requirements

1. **`Content-Type: application/json`** — otherwise Vagrant downloads the body and runs `bsdtar` as if it were a `.box`.  
   `raw.githubusercontent.com` serves these files as `text/plain` → broken.
2. **No `@` in the URL** — Vagrant 2.4.x `CredentialScrubber` / Ruby `URI` treats `@…` as userinfo and raises  
   `URI::InvalidURIError: password component depends user component` during `BoxAdd#add_from_metadata`.  
   That rules out jsDelivr paths like `cdn.jsdelivr.net/gh/org/repo@main/...`.

Primary host: **GitHub Pages** (`.github/workflows/pages.yml`):

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "cloud-image/ubuntu-24.04"
  config.vm.box_url = "https://alchemy-solutions.github.io/vagrant-cloud-images/boxes/ubuntu-24.04.json"
  # Prefer an explicit provider; some plugins (e.g. vagrant-qemu) may probe libvirt first.
  # config.vm.provider "qemu"
end
```

```bash
curl -sI "https://alchemy-solutions.github.io/vagrant-cloud-images/boxes/ubuntu-24.04.json" | grep -i content-type
# expect: application/json
```

Catalogs include `libvirt`, `qemu`, and `virtualbox` provider entries where built (see each JSON).

### One-time repo setup

1. **Settings → Pages**
2. **Build and deployment → Source** → **GitHub Actions**
3. Merge/push (or **Actions → Deploy box catalogs to GitHub Pages → Run workflow**)

Provider `.box` files remain GitHub Release assets tagged `{box-name}-{version}`.
