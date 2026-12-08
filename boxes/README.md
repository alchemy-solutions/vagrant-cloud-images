# Vagrant box catalogs

Each `*.json` file is a [Vagrant box metadata](https://developer.hashicorp.com/vagrant/docs/boxes/format#box-metadata) catalog for one box name.

**Important:** point `config.vm.box_url` at a URL that returns `Content-Type: application/json`.  
`raw.githubusercontent.com` serves these files as `text/plain`, and Vagrant then tries to extract the response as a `.box` archive. Use jsDelivr instead:

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "cloud-image/almalinux-10"
  config.vm.box_url = "https://cdn.jsdelivr.net/gh/alchemy-solutions/vagrant-cloud-images@main/boxes/almalinux-10.json"
end
```

Verify Content-Type:

```bash
curl -sI "https://cdn.jsdelivr.net/gh/alchemy-solutions/vagrant-cloud-images@main/boxes/almalinux-10.json" | grep -i content-type
# application/json; charset=utf-8
```

Provider `.box` files are GitHub Release assets tagged `{box-name}-{version}` (for example `almalinux-10-10.3.20261116.0`).
