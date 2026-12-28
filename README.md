# IPTV2Plex

![IPTV2Plex](icon.png)

[Changelog](CHANGELOG.md)

IPTV channel management, a virtual HDHomeRun tuner and XMLTV for Plex Live TV.
Independent project. No affiliation with Plex, Unraid or broadcasters.

## Installation

Once available, search for IPTV2Plex in Unraid Apps. For manual installation in Unraid Docker, use
`ghcr.io/xibix1980/iptv2plex:latest` in bridge mode, map TCP 8787 to 8787, and mount a persistent
directory at /config with write access for UID 99 and GID 100. Run as 99:100.
Open http://SERVER:8787 and select channels. Add SERVER:8787 in Plex Live TV
and select http://SERVER:8787/guide.xml for listings. Replace SERVER with your LAN hostname or IP.

**Trusted networks only.** Management has no authentication. Do not expose port 8787 to the internet.
Use only streams and guide data you are authorized to use. Availability varies by region and provider.

## Migration

Back up /config. Edit the existing container repository, keeping the original /config mapping,
port, BASE_URL and DEVICE_ID. Do not run two containers against the same database.
Stop using the local update script after switching to registry updates.

[Support](https://github.com/XIBIX1980/IPTV2Plex/issues) - Remove private addresses and tokens before posting logs.
