# AI Note Card Console（AI 录音卡控制台）

一个本地 macOS Web 控制台，面向使用本文档所述协议的通用 **AI Note** 蓝牙录音卡（实测固件 `1.6.1` / SDK `0.3.0`）。它直接通过 BLE 连卡，浏览和删除卡上录音，通过卡片自带的 Wi-Fi AP 下载 `.raw`，转成 Ogg / 16 kHz WAV，并交给知了（Cicada）转写和总结。不需要官方 App、账号或配对密钥，也不需要刷固件。

**卡片负责录音，Mac 负责导出和转写。** 卡片的 BLE 实时流大约 20 秒就会被固件断开，所以控制台顶部的录音 UI 只是展示，不是可用的录音器。真正录音请用卡片上的按键，录完再从控制台导出。

本项目是独立的互操作项目，与任何录音卡厂商无关，也未获得其背书或支持。仓库不包含厂商固件、账号、app key 或配对密钥。请只在你自己拥有的设备上使用，并遵守适用的录音和隐私法律。

## 界面截图

![AI 录音卡控制台](docs/screenshot.png)

顶部录音 UI 只是展示；卡片的 BLE 实时流约 20 秒即断。真正录音请用卡片按键，再从下方“卡上录音”表导出。截图中的设备地址和本机录音路径已脱敏。

## 功能

- 发现广播名以 `AI Note` 开头的卡片（实测固件 `1.6.1` / SDK `0.3.0`）；显示电量、固件 / SDK、原始存储读数、BLE 日志。
- 卡上录音浏览：文件名、起止时间、时长、大小；全选 / 多选、单条删除、批量删除、导出列表 CSV。
- 通过卡片 Wi-Fi AP，用 V2 `filect` 协议下载卡上音频；转成 Ogg Opus 和 16 kHz 单声道 WAV。
- 音频保存到知了导出目录下的 `录音文件/`；知了转写的 Markdown 留在导出目录本身。
- 卡上导出完成后，自动用 `open -a Cicada` 一次性打开本次导出的所有 WAV，知了随即导入、转写、总结并写 Markdown。
- 页面内确认弹窗、删除后核对、卡上操作互斥（读取 / 删除 / 导出），避免请求重叠。
- 本机录音列表：播放、用知了打开、Finder 显示、删除。
- 短录音和 BlackHole 实时桥仅作演示（见限制）。
- CLI：`note_card_client.py` 查询设备信息、实时录音。

## 工作原理

- **BLE 控制**：明文 ASCII 帧，`*APP#<cmd>#...#` → `*DEV#<cmd>#...#`。不需要 bonding、官方 App 或账号。服务 `06068d0c-6b97-11ef-b864-0240ac120002`，写 `06068d1c-6b97-11ef-b864-0241ac120002`，通知 `06068d2c-6b97-11ef-b864-0242ac120002`。电量使用标准 BLE 服务 `0x180F` / `0x2A19`。
- **实时音频**：80 字节 Opus 包，48 kHz、2 声道、20 ms 一包，约 32 kbps。固件约 20 秒断开 BLE。
- **卡上文件**：原始 Opus `.raw`。列表用 `*APP#getlist#` + 分页 `*APP#listreq#`；删除用 `*APP#delfile#<sn>#<name>#`。
- **Wi-Fi 下载**：卡片开自己的 AP（`*APP#wifi#1#`），Mac 用 CoreWLAN 小工具（`wifi_helper.swift`）加入，然后在 `192.168.4.1:9527` 上走 TCP `filecmd#1` + `filect` V2。完成后恢复 Mac 原 Wi-Fi，并关闭卡片 AP。
- **交给知了**：导出的 WAV 用 `open -a Cicada` 一次性打开；知了导入后把 Markdown 写到它配置的导出目录。

协议细节见 [PROTOCOL.md](PROTOCOL.md)。

## 实测硬件

在通用 **AI Note** 卡上实测（广播名 `AI Note <后缀>`）：

- 固件 `1.6.1` / SDK `0.3.0`。
- BLE 控制、实时 Opus 流已验证。
- 卡上 `.raw` 文件、Wi-Fi AP、`filect` 下载、删除已验证。
- 同一硬件家族会以不同品牌销售；这个白牌型号没有公开规格书或拆解资料。

协议**不暴露**：主控 SoC、RAM、Flash 型号、麦克风数量、电池容量（mAh）、蓝牙版本 / PHY。公开协议表把 `*APP#mem#` 描述为 `<free>#<total>#`，但单位未确认；不要拿它判断剩余空间。

卡片固件把单次 BLE 会话限制在约 20 秒。厂商手机 App 也是“分段录音 + 合并分段”；长录音本来就该在卡片上完成。

### 与其他型号的兼容性

只实测过一台：广播名 `AI Note <后缀>`，固件 `1.6.1` / SDK `0.3.0`。

公开资料（一位固件工程师的工作日志，含厂商协议表、抓包和单变量实验，**不是官方文档**）显示，这套协议属于 **RDX 协议族**，上层框架叫 TideX / 潮汐；`NvEasy` 不是 SDK 或品牌名，而是广播里的 6 字节厂商 Id mark 示例。同一份协议被多个品牌 / 形态共用，公开记录里能看到 Notta、Raycon、TingNao、NingQu 等 20+ 品牌配置。

关键点：Id mark 白名单在 **App 侧**（扫描过滤），不在设备侧。因此按 GATT UUID 直连、不按名字 / Id mark 过滤的本地工具，在同族跨品牌时反而比官方 App 更容易连上。真正的设备侧门槛是 `appkey` 鉴权和绑定状态。

换另一张卡之前，先运行：

```bash
.venv/bin/python note_card_client.py --info --name "<卡片广播名>"
```

`--name` 是前缀匹配；不是 `AI Note` 的 RDX 卡（例如 Notta Memo）要传它自己的广播名。然后检查：

- 广播 Manufacturer Data 里有 RDX 结构（`16 FF` / `1A FF` / `1B FF`），录音卡 PID 为 `602`；记下 Id mark、Ver、Ability。
- 私有服务 / 写 / 通知 UUID 与上面一致（可用 LightBlue、nRF Connect 比对）。
- `*APP#version#` 返回 `*DEV#version#<sw>#<hw>#`；`battery`、`authsn`、`mem`、`getlist` 有 `*DEV#...` 回复。
- `*APP#record#1#0#0#` 能产生 `*DEV#stream#` 包，且是 80 字节 Opus。
- 文件传输走 `flist` / `listreq` + `opusfile` / `filect`，或者卡片 Wi-Fi AP（默认 SSID `AINote`、密码 `88888888`，以 Ability 位为准）。

如果 UUID 不对，说明不是 RDX 族（例如 CB08/SoniCloud、ReAI 是另外的协议），工具大概率不兼容；UUID 对但无回复，先检查 notify 订阅、write-without-response、MTU，再考虑 appkey 鉴权（不要暴力试 key）。卡住时可以试 `*APP#custom#rdxclose#1#` 释放 RDX 会话。

公开来源：[HK-bruc1/Work-Report](https://github.com/HK-bruc1/Work-Report)（第三方工作日志，非官方文档；没有官方兼容列表）。

## 环境要求

- macOS 14 或更高（在 macOS 27.3 实测）
- Python 3.11+（在 3.15 实测）
- `ffmpeg` 和 `libopus`：

  ```bash
  brew install ffmpeg opus
  ```

- Xcode Command Line Tools（`swiftc`），用于 Wi-Fi 加入助手
- 可选：[BlackHole 2ch](https://existential.audio/blackhole/)，用于实时桥
- 可选：知了（Cicada），用于转写和总结（独立 App；本项目只调用 `open -a Cicada`）

首次运行时允许 macOS 的蓝牙权限（系统设置 → 隐私与安全性 → 蓝牙）。

## 安装与运行

```bash
git clone https://github.com/aiist007/ai-note-card-console.git
cd ai-note-card-console
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python note_card_ui.py
```

打开 <http://127.0.0.1:8765>。也可以运行启动脚本：

```bash
chmod +x note-card-console.command
./note-card-console.command
```

如果卡片正被厂商手机 App 占用，先在 App 里断开，或关掉手机蓝牙；手机占着时卡片不会广播。长时间导出建议让 Mac 保持唤醒（可以用 `caffeinate -dimsu`）。

## 使用流程

1. 点“连接录音卡”，再点“刷新卡上列表”。
2. 勾选一条或多条卡上录音，点“导出音频”。
3. 在页面内确认。导出期间 Mac 会短暂加入卡片 Wi-Fi AP，无法上网。
4. 程序下载 `.raw`，把 Ogg + 16 kHz WAV 写到 `录音文件/`，恢复 Wi-Fi，并在知了里打开本次导出的所有 WAV。
5. 知了导入、转写、总结，并把 Markdown 写到它的导出目录。
6. 删除：用行尾“删除”，或勾选多条后“批量删除”。程序会重新读取卡上列表核对，文件还在会提示“删除未生效”。

## 文件放在哪里

```text
$(defaults read com.wquguru.cicada exportFolder)/录音文件   # 音频
$(defaults read com.wquguru.cicada exportFolder)            # 知了 Markdown
```

如果没配置知了导出目录，回退到程序目录下的 `recordings/`。本机录音列表只显示文件名以 `note-` 或 `card-` 开头的音频，Markdown 不会被列出或改动。

## 卡片 Wi-Fi 导出

1. 控制台让卡片开 AP（`*APP#wifi#1#`），从 BLE 响应里读 SSID / 密码。
2. `wifi_helper.swift` 用 CoreWLAN 加入该 AP，等待 `192.168.4.x`。
3. 连接 TCP `192.168.4.1:9527`，发 `filecmd#1`（READY），再发 `*APP#filect#0#<sn>#1#0#0#`。
4. 拼接 `*DEV#filect#...` 数据帧，直到文件完整。
5. 原始 Opus 包转成 Ogg + 16 kHz 单声道 WAV；恢复 Mac 原 Wi-Fi，并关闭卡片 AP（`*APP#wifi#0#`）。

如果导出失败时卡片 AP 还开着、BLE 又消失了，等 AP 超时或给卡片断电重启。

## 限制与安全

- 卡片约 20 秒就会断开 BLE。顶部录音 UI 和 BlackHole 实时桥仅作演示，不要用于会议。
- Wi-Fi 导出期间 Mac 会临时断网；页面在 `127.0.0.1` 上，本身不受影响。
- `filect` / `filecmd` 行为跟固件有关；只在 `1.6.1` / SDK `0.3.0` 上验证过。
- 卡片不是 USB 大容量存储，也不是 CoreAudio 输入设备；Finder 看不到它，所有访问都通过 BLE 和卡片 Wi-Fi AP。
- 卡片麦克风增益偏低；录音时尽量靠近卡片，转写效果会更好。
- 删除卡上文件后，`mem` 原始读数可能不会立即变化；不要拿它判断剩余空间。
- **不要发送 `*APP#format#`、`*APP#default#`、`*APP#ota#`、`*APP#upgrade#`、`*APP#bound#` / `*APP#unbound#`。** 本项目没有实现这些命令，误发可能导致卡片变砖或解绑。

## 排障

- **找不到卡片**：多半是厂商手机 App 占着 BLE。先在 App 里断开、关掉手机蓝牙，或把卡片靠近 Mac。
- **`No route to host` / AP not found**：重试导出。如果卡片 AP 卡住且 BLE 消失，给卡片断电重启再试。
- **知了没有打开**：确认 `open -a Cicada /path/to/file.wav` 可用，且已安装知了。
- **点击没反应**：强制刷新页面（Cmd+Shift+R）。控制台用页面内确认弹窗，不用浏览器原生 `confirm()`，因为浏览器可能静默拦截原生弹窗。
- **端口被占用**：运行 `note_card_ui.py --port 8766`。

## 命令行（CLI）

```bash
# 查询设备信息
.venv/bin/python note_card_client.py --info

# 实时录音（仅演示；卡片约 20 秒断连）
.venv/bin/python note_card_client.py --record 10 --out memo.opus --wav
```

## 协议

BLE 命令、文件列表 JSON、Opus 流格式和 Wi-Fi `filect` 细节见 [PROTOCOL.md](PROTOCOL.md)。

## 许可证

MIT，见 [LICENSE](LICENSE)。
