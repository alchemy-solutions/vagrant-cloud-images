# Vagrant box catalogs

Each `*.json` file is a [Vagrant box metadata](https://developer.hashicorp.com/vagrant/docs/boxes/format#box-metadata) catalog for one box name.

After publish, use:

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "cloud-image/almalinux-10"
  config.vm.box_url = "https://raw.githubusercontent.com/alchemy-solutions/vagrant-cloud-images/main/boxes/almalinux-10.json"
end
```

Provider `.box` files are GitHub Release assets tagged `{box-name}-{version}` (for example `almalinux-10-10.2.20260817.0`).
