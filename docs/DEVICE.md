# Inside the Tiiny Pocket: hardware, OS and services

What runs on the device and how it's put together, seen over SSH. Since December 2026 SSH (and root through `sudo`)
is an official, documented Tiiny feature: [dev.tiiny.ai SSH reference](https://dev.tiiny.ai/#/api-reference-ssh)
(`tiiny ssh enable`, then `ssh -p 3588 tiiny@<device-ip>`).

**How this was gathered:** read-only commands as a normal user, plus `docker ps`/`inspect` and `docker exec` that only
reads. Nothing on the device was changed. Checked on **2026-12-10, TiinyOS 0.1.60** (desktop app 1.1.0) unless a
section says otherwise; marks as in [API.md](API.md), with **ssh** = seen on the device. Serial numbers, UUIDs, MACs
and addresses are left out.

**Check your own:** [`tools/device_inventory.sh`](../tools/device_inventory.sh) prints all of this for your device
and masks serials and addresses, so the output is safe to share:

```bash
ssh -p 3588 tiiny@192.168.1.50 'bash -s' < tools/device_inventory.sh
```

Tiiny's own rules for SSH apply: leave Tiiny's containers, systemd units, packages and partitions alone, and check
which ports are free before running your own service. Nothing here is a how-to for changing Tiiny's parts.

## Hardware (**ssh**, 2026-11-01 to 2026-12-10)

| part | what | how to see it |
|---|---|---|
| SoC | **CIX "Sky1"** (`cix,sky1`; device-tree model "Tiiny Pocket Lab"). Not Rockchip: the `3588` seen on the USB link is the SSH port | `/proc/device-tree/compatible` |
| CPU | 12 cores, ARMv9.2 with SVE2: 8× Cortex-A720 (binned, max 2.2-2.6 GHz per core) + 4× Cortex-A520 (1.8 GHz) | `/proc/cpuinfo` (parts `0xd81`, `0xd80`), `cpuinfo_max_freq` |
| GPU / VPU | Arm Mali (driver `cix-gpu-*`), video unit; not used by the model service | packages, `/sys/class/devfreq` |
| SoC NPU | the Sky1's own NPU (~30 TOPS, `npu-thermal` zone); software for it is installed (`cix-npu-onnxruntime`, `cix-mnn`) but the models don't run on it | packages |
| **Model NPU** | a separate accelerator on **PCIe 4.0 ×4**, PCI id `1f6b:0c00`, kernel driver **`houmo,xh2a`** (Houmo AI). The API calls it `dnpu` ("160 BF16 TOPs") with its own **48 GB** (~47.9 GiB usable). It matches Houmo's public "Manjie M50" specs (160 TOPS, 48 GB LPDDR5X, ~10 W); the product name isn't printed anywhere on the device | `/sys/bus/pci/devices/*` |
| RAM | **32 GB** LPDDR5/5X on the SoC side (31 GiB in `free`), 640 MiB CMA, + 16 GB swap on the NVMe. The NPU's 48 GB is separate and not visible to Linux | `free -h` |
| Storage | ~1 TB **KIOXIA NVMe** `KEG70ZNT1T02` on PCIe 4.0 ×4 | `/sys/class/nvme/nvme0/model` |
| Wi-Fi / Bluetooth | **MediaTek MT7922**: Wi-Fi 6E on PCIe 2.0 ×1 (`mt7921e`) + **Bluetooth 5.3** on internal USB (`0e8d:7922`, `btusb`/`btmtk`) | `lspci`-style list in the script |
| Wired | no built-in Ethernet. The USB-C link is a gadget NIC (`usb0`); a USB-C 2.5G adapter (RTL8156B) works as `eth0` | `ip link` |
| Sound | an HDA codec on the SoC (`cix-ipbloq-hda`, "CIX SKY1 EVB HDA") | `/proc/asound/cards` |
| Power | mains only, no battery. Idle ~45-50 °C in every thermal zone. The model NPU draws ~6 W idle, ~11-12 W while generating (Houmo's `hm_smi`, inside the model service) | `/sys/class/thermal` |

**Memory speed** (2026-11-28, [`tools/mem-bandwidth.sh`](../tools/mem-bandwidth.sh), STREAM, no sudo):
- SoC RAM: **~39 GB/s copy, ~37 GB/s triad** on all 12 cores (one 4-core cluster alone: 17-19 GB/s). The Sky1's
  theoretical peak is ~96-100 GB/s (128-bit LPDDR5/5X), so ~40 % from the CPU is normal.
- Model NPU: Linux can't measure its memory directly. From real generation (`/api/generate`: model size × tokens/s):
  a dense 27B (18.7 GB) at ~10.1 tok/s = **~190 GB/s effective**, a lower bound. That's ~5× the SoC side, and why
  models must fit in the NPU's own 48 GB: the PCIe 4.0 ×4 link from host RAM tops out at ~7.9 GB/s.

## Disk layout, updates and boot (**ssh**)

The 1 TB NVMe (`lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,MOUNTPOINT`):

| partitions | size | label | what |
|---|---|---|---|
| p1, p2 | 512 MB each | `boot_a`, `boot_b` | boot, A/B |
| p3, p4 | 16 GB each | `root_a`, `root_b` | the OS, A/B, read-only; updates install to the other slot (RAUC) |
| p5 | 4 MB | `misc` | |
| p6 | 16 GB | `swap` | swap |
| p7, p8 | 512 MB each | `vbmeta_a`, `vbmeta_b` | dm-verity hashes for the two root slots |
| p9 | 20 GB | `overlay` | writable overlays for `/etc` and `/var` (so your SSH key, users and Bluetooth pairings survive a reboot) |
| p10 | 2 GB | `recovery` | recovery boot |
| p11 | 10 GB | `recovery-data` | the account and recovery database (see below) |
| p12 | ~872 GB | `data` | **`/data`, LUKS-encrypted**: models, vault, apps, Docker |

- **Updates:** RAUC A/B (`aibox-rauc`). After an update boots, `upgrade-boot-confirm` / `upgrade-trial-confirm`
  timers mark the new slot good; if it doesn't confirm, the next boot goes back to the old slot. On 2026-12-10 the
  device ran from slot A after the 0.1.60 update.
- **Boot:** UEFI, Debian 12 kernel `6.6.89-generic` built by the ODM (`lcfc-build`), command line `acpi=off`,
  `disable_verity`. No graphical login starts (GNOME 43 is installed but no display manager is enabled); a console
  login runs instead.

### Why the API answers 502 after a power cycle

`/data` is encrypted, and Tiiny's `authd` daemon unlocks it. Until it has (after the TiinyOS app has connected or
`tiiny login` has run, see API.md), the containers that serve the API haven't started:
`tiiny-compose-first-unlock.service` starts them after the first unlock. So every API route answers 502 until then.
Not rechecked on 0.1.60 (that needs a power cycle).

`authd` (Go, `tiiny-authd` 0.1.1) keeps its account and recovery database on `recovery-data` (p11), which it mounts
for a moment every ~5 minutes and unmounts again; that mount/unmount in `dmesg` is normal. Account recovery works
through Tiiny's cloud: an emailed code (valid 5 minutes) plus a recovery blob that is stored wrapped (encrypted), not
in plain text. Read from the daemon's unit files and embedded strings, 2026-11-01 (TiinyOS 0.1.37).

## Software (**ssh**)

- **Debian 12 (bookworm)** on CIX's SDK image: `cix-*` packages for the GPU, VPU, ISP, SoC NPU (onnxruntime, MNN),
  llama.cpp, OP-TEE, audio DSP, Bluetooth and Wi-Fi; GNOME 43; Docker 27.3.
- Left over from the factory image, not used by TiinyOS: `chatbot-gradio`, `face-recognition-gradio`,
  `image-multichat-gradio`, `sd-demo-streamlit`, `ai-demo-manager`, and benchmarks `hpl`, `mlucas`, `stressapptest`.
- Tiiny's own layer: `aibox-*` (RAUC, OTA, USB-C gadget, Docker config), `usb-network` 1.0.3 (the USB link and its
  DHCP), `tiiny-authd`, `tiiny-wifi` 0.1.3, `upgrade-service` 0.4, `tiiny-nginx-gateway` 1.0.8, `web-agent-watch`
  0.1.4, `auto-detection-service`.
- List them yourself: `apt list --installed 2>/dev/null | grep ',local\]'` (Tiiny's SSH page says to leave these at
  their versions and not to run `apt upgrade`).

## Services and ports (**ssh**, 0.1.60)

Only a few ports are open to the network: **80** (nginx), **3588** (SSH), **39218** and **39217/udp** (discovery),
**5353/udp** (mDNS), **8004** (assistant) and any app you install (Tiiny Studio from the app store: **7860**).
Everything else listens on `127.0.0.1` and is reached through nginx on port 80:

| port | service | runs in | reached through port 80 as |
|---|---|---|---|
| 8800 | **model service** (`tiiny_model_service`) | container `tiiny_model` (privileged) | `/api/v1/models/`, `/npu/`, `/statistics/`, `/file/`, `/media/`, `/model-logs/`, `/mem/`, `/v1/*`, `/rerank`, `/listen`, `/api/generate`, `/api/tags`, `/api/ps`, `/health` |
| 8888 | system and account service | container `aibox` | `/api/v1/account/`, and everything not matched elsewhere (so `/api/v1/sys/*`) |
| 8880 | apps (App Farm) | container `compose-manager` | `/api/config`, `/api/services` |
| 5003 | vault / knowledge base | container `kb_service` | `/kb/*` |
| 5004 | embedding model for the vault: llama.cpp on the **CPU**, `Qwen3-Embedding-0.6B` Q8_0 | container `vault-llama` | (internal) |
| 1234 | **title model**: llama.cpp on the **CPU**, a 1.9 B Qwen3.5-family model, Q4_0, 8K context | container `vault-llama` | `Host: title-model.api.tiiny` |
| 5006 | OCR server for the vault | container `vault-ocr` | (internal) |
| 5005 | connectors (mail, calendar, X, ...) | container `connectors` | `/connectors/`, `Host: connector.api.tiiny` |
| 8004 | on-device assistant | container `conversation-service` | `/v1/chat/` (also open directly; needs the key) |
| 8765 | agent skills | container `skill-host` | (internal) |
| 11451 | backup / restore | container `tiiny-backup` | (internal) |
| 18080, 19090 | Traefik, with a controller that builds its routes from the update service's files | container `tiiny-gateway` | `Host: *.managed.tiiny`, and the `/services/<backend>/` prefixes |
| 5555 | update service (`upgrade-service`; a dashboard at `/`) | host | `/upgrade/api/*`, `Host: hardware-upgrade.api.tiiny` |
| 6666 | `authd` | host | `Host: auth.api.tiiny`, the unlock and password routes |
| 8777 | Wi-Fi service (`tiiny-wifi`) | host | `Host: wifi.api.tiiny`, `/services/wifi/` |
| 39218, 39217/udp | discovery (`discovery_agent.py`: `GET /device.json`, broadcast) | host | direct |

- nginx passes the `Authorization` header through; each service checks the key itself.
- `web-agent-watch` watches `/data/backend/webapp/nginx/*.conf` and reloads nginx when an app adds a route.
- Timeouts per route: [SERVICE-TIMEOUTS.md](SERVICE-TIMEOUTS.md) (0.1.39; `tools/audit-service-timeouts.sh` reruns it).
- The two small CPU models explain why chat titles and vault search work while the NPU is busy with another model.

## Containers and model images (**ssh**, `docker`, 0.1.60)

`docker` needs root or the `docker` group (`sudo usermod -aG docker $USER`, then log in again).

- Tiiny's containers are named `<name>-0.1.60` (the TiinyOS version; `-0.1.62` after the 2026-12-11 update, which only
  swapped the images: same services, ports and settings), all use the host network, restart `always` or
  `unless-stopped`: `tiiny_model`, `aibox`, `compose-manager`, `kb_service`, `vault-llama`, `vault-ocr`,
  `connectors`, `conversation-service`, `skill-host`, `tiiny-backup`, `tiiny-gateway`. Only `tiiny_model` is
  privileged (it drives the NPU).
- `aibox` is the system and account service, with a built-in Tailscale client for remote access: see
  [aibox](#aibox-the-system-service-and-remote-access) below.
- **Each model has its own runtime image**, named after the model and its build date: `qwen3_tts_1.7b_base:20261106`,
  `parakeet_tdt_0.6b_v3:20261110`, `qwen/qwen3.5-9b:256k_turbo_20261030`, `hunyuan3d:20260920`, ... (~100-500 MB
  each; the weights live separately under `/data`). Images come from `images.tiinycdn.com` and `registry.tiiny.cloud`.
- **Old images stay behind:** earlier builds of the system containers (several `aibox`, `vault`, `tiinymodel`,
  `webapp` builds of 0.2-3 GB each) are still on disk after updates. On our device `/data` was 94 % full (765 of
  858 GB), mostly models.
- **Apps** from the App Farm run as their own Compose projects with their own network, e.g. Tiiny Studio:
  `wa-tiinystudio-studio` from `registry.tiiny.cloud/wa-tiinystudio`, published on port 7860.
- Right after boot the device clock is corrected backwards (by ~14 h on 2026-12-10), so `docker ps` shows every
  container as "Up Less than a second" for hours.

## How the services work inside (**ssh**, `docker`, 2026-12-10, 0.1.60)

**Model service** (`tiiny_model`): a compiled Python app (Nuitka) that starts **one container per loaded model**
(named `<model>_<timestamp>_<id>_runtime_`, serving on its own port; the model's image is the per-model runtime image
above). It reads the catalog from Tiiny's model server and downloads weights from `models.tiinycdn.com`. Its state
is in `/data/backend/tiiny_model_data`: `model_config.json` has, per installed model, the folder, version, runtime
image, NPU share (`npu_usage`), load time, context window and how thinking is controlled. Besides
`chat_template_kwargs.enable_thinking`, the catalog names a **top-level `thinking_budget_tokens` field** for capping
thinking (**spec**: seen in the catalog, not tested yet). The model-logs API (`/api/v1/model-logs/`) is backed by a
SQLite index with full-text search over short previews of each model's log lines.

**A model on disk** (Qwen3.5-9B-Turbo, build 20261030, 6.6 GB):

| file | what |
|---|---|
| `model/lm/bundle.bin` (5.4 GB), `lm/draft`, `lm/prefill` | the language model compiled for the Houmo NPU, with a draft model for speculative decoding |
| `model/dflash/` | codebooks for its "dflash" speculative decoding |
| `model/model.q8_0.gguf` (1.1 GB), `mmproj.q8_0.gguf` | GGUF parts (Q8_0) |
| `model/vision/bundle.bin` + `*.hmm` | the vision encoder, precompiled for **9 fixed image sizes**: 448×1216, 352×1440, 1440×352, 1216×448, 992×544, 832×672, 736×736, 672×832, 544×992 (width × height). Images are fitted to one of these |

### aibox: the system service and remote access

`aibox` (container `aibox-0.1.60`, port 8888) is a Go program (`ai-box`, Gin) that serves `/api/v1/sys/*` and the
account routes, the catch-all behind port 80. Its parts, from the function names in the binary:

| part | what it does |
|---|---|
| `sys` | storage figures (models, apps, other Docker data, system), the serial number, "power on when plugged in", power off and reboot (through systemd over D-Bus) |
| `experience` | packs Docker logs, system logs and the journal into one archive: the log bundle behind sending feedback |
| `auth` | checks API keys and gets a device attestation, both through `authd` |
| `config` | the account server, the cloud service URL, the Tailscale switch |
| `tailscale` | a remote-access controller (below) |

It runs as root on the host network with network-admin rights and a tunnel device (for Tailscale), and mounts `/data`
and the Docker socket read-only, the journals, EFI variables, the hardware (DMI) info and `/home/tiiny/.ssh`
(presumably how `tiiny ssh enable` adds your key).

**Tailscale (remote access, not active yet).** `aibox` bundles `tailscale`/`tailscaled` 1.104 and is switched on by
`AIBOX_TAILSCALE_ENABLED=true`. On our device (2026-12-10) it had never been used: logged out, `WantRunning: false`,
no control server set, no peers. From the strings in the binary, switching it on runs `tailscale up` with an auth key
handed to `aibox` through its API, a hostname, `--ssh=false`, `--accept-routes` and optionally
`--advertise-routes` / `--advertise-exit-node`. There's **no `--login-server`**, so it would log in to Tailscale's
own control servers (tailscale.com), not a server of Tiiny's. Its status answer includes the device's API key and
API/model URLs on the tailnet, so the app can reach the Tiiny from anywhere. Whose tailnet the device would join and
who issues the auth key isn't visible on the device; we've asked Tiiny.

**What it sends today:** even unused, `tailscaled` runs without `--no-logs-no-support`, so (Tailscale's default) it
uploads its own diagnostic log, network checks, DNS setup and link changes, ~1 KB at a time, to
`log.tailscale.com`, and probes Tailscale's relay (DERP) servers for latency. On 2026-12-10 its one open internet
connection went to an address registered to Tailscale Inc. It carries no chat or app data: Tailscale only ever sees
network traffic, and none goes through it while it's logged out.

**Qwen4-35B-A3B** (Store build `256k_turbo_20261210`, 2026-12-11, 0.1.62; it doesn't load on 0.1.60): 41 GB on disk.
- `model/lm/weights/bundle.bin`, **18.5 GB** for 35B parameters: ~4.3 bits per weight with scales, so **4-bit**
  weights (the build's own name says "W4Bfp8"). It uses about 23 GB of NPU memory (`npu_mb` 23128, half the NPU).
- `model/model.gguf`, **21.3 GB** but only 2 tensors at **Q8_0**: Qwen4's large n-gram and token embedding tables. These
  are lookups, so they live in system RAM on the CPU side, not on the NPU.
- `model/lm/graphs/`: prefill graphs for 256, 512 and 1024 tokens, a 1-token decode graph and `verify_6` / `verify_8`
  graphs that check 6 or 8 drafted tokens at once (speculative decoding, with `dflash/` and an MTP draft). Plus
  `vision/` and `mmproj.gguf` for images. Reasoning effort: `low`, `high` (default), `xhigh`.

**Chat history** (`conversation-service`, `/v1/chat/` on port 80 and 8004): the TiinyOS app's conversations, in
SQLite. Besides listing, searching, reading and renaming conversations it can export a day as text, sync chats into
the vault (`kb-sync`), back up and restore, and import from a local export or a **Cherry Studio** snapshot. It checks
the API key with authd.

**Skills** (`skill-host`): Claude-style skills (a folder with `SKILL.md`), installed from Tiiny's skill hub, which
must serve a signed index; it syncs hourly. Stored under `/data/backend/skill-host/skills/`.

**Connectors**: their agent uses the model service (`/v1` on 8800). Gmail and Outlook go through Tiiny's mail relay
(`unimail.online.tiiny-svr.com`); WhatsApp runs through a bridge the connectors service manages on the device.

**Vault** (`kb_service`): embeds with `Qwen3-Embedding-0.6B` (1024 dimensions) on the CPU llama-server, uses the CPU
title model for quick query analysis, and runs its memory processing nightly from 23:00 to 06:00 (hourly otherwise),
with the summary model taken from the model service (see [PRIVACY.md](PRIVACY.md) for what the vault keeps about
your chats).

**Updates** (`/data/raw_data/upgrade`): every version's `docker-compose` file is kept (0.1.33 ... 0.1.62), and each
service's image is pinned by digest. The gateway controller turns `x-tiiny-gateway` blocks in the compose file into
Traefik routes (e.g. `backup.managed.tiiny` → the backup service).

**Disk use by images** (`docker system df`): 47.6 GB of images on our device. About 28 GB (counting shared layers
twice) are **earlier builds of Tiiny's system containers left behind by updates**; ~26 GB are model runtime images
for installed models (needed); the rest are apps. Tiiny's SSH page says not to prune images yourself.

## Bluetooth and audio (**ssh**, 2026-12-09)

The hardware and software for Bluetooth are all there, but Bluetooth is **switched off in software**
(`rfkill` soft-block) and nothing in TiinyOS or the API uses it:

- `btusb`/`btmtk` load, controller `hci0` comes up, `bluetoothd` (BlueZ 5.66) runs, and a
  **`bluetooth-autoconnect`** service is enabled and running (it reconnects trusted devices).
- PipeWire 0.3.65 with its Bluetooth plugin (`libspa-0.2-bluetooth`, A2DP and headset/HFP) is installed.
- So a headset paired ahead of time would reconnect by itself, once Bluetooth is allowed on. There's no API or app
  setting for it yet.

## The model NPU's software (**ssh**, 2026-11-21, 0.1.39)

- Linux has only Houmo's kernel driver (`xh2a`) and HAL library; the model runtimes (and `hm_smi`) live inside
  Tiiny's model containers. There's no Houmo compiler or SDK on the device.
- Houmo's licence on the device (`/opt/upgrade-service/houmo/LICENSE`) forbids reverse engineering the runtime, so a
  community NPU toolchain built from these files isn't an option; only Houmo or Tiiny can provide one.
- The supported way to bring your own model is the import API (`/api/v1/models/import*`): fine-tunes of a few base
  models only (see API.md).

## History

- **Wi-Fi reload loop (up to 0.1.39, gone in 0.1.60):** `wifi-health.sh` checked a hard-coded `phy0`, but each driver
  reload gives the Wi-Fi a new number (`phy1`, `phy2`, ...). After one recovery the check failed forever and reloaded
  the Wi-Fi driver every 2 minutes. Diagnose an older device with
  [`tools/wifi-loop-diagnose.sh`](../tools/wifi-loop-diagnose.sh). On 0.1.60 the script and its timer are removed.
- **No graphical login (0.1.37):** an earlier build looped on GDM; since then no display manager is enabled.

## Not covered here

Security findings go to Tiiny first and aren't published here until they've had a chance to fix them.
