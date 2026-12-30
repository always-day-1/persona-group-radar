# 认知空间（Group Radar）

> **Beta 提示**：当前为 **Beta 版**（`0.5.1-beta.1`），交互细节、聚类质量与多端体验仍在持续打磨中。欢迎试用反馈，也欢迎直接提 Issue / PR 一起改进。

Persona 扩展与已签名自定义插件市场仓库：把飞书群聊按话题整理好，只把真正有新信息的推到眼前，帮你「亲自水群，亲自回复」。

## 市场签名公钥（Ed25519）

本市场已启用 Persona 原生 **Ed25519 信封签名**（`persona-extensions.json`）：

- **签名公钥（Signing key）**：
  ```text
  ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs=
  ```
- **Key ID**：`5a1e5fc7e781b62f`

> **验签说明**
> - **不填公钥也能正常安装与升级**：Persona 会按普通未签名市场解析，页面保留第三方未验签的橙标提示。
> - **填了公钥可自动验签、去橙标防篡改**：Persona 每次拉取市场索引与升级都会自动验证 Ed25519 信封签名与压缩包 SHA-256，防止仓库或镜像被篡改，并显示为「第三方签名 · `always-day-1`」。
> - 第三方市场签名仅证明发布者身份、防篡改，不会跳过默认沙箱，安装后仍需仅关闭 `group-radar` 单个扩展的沙箱以只读访问本机 `larkx.db`。

## 功能简介

- **速览**：最上面集中展示重要与正在热聊的话题（最多 5 条，必看在前、其余按热度排序），标注表情、标题、来源群、一句话结论与是否必看；下方按群列出其他话题，一行一条。
- **群聊**：进入单个群查看全部话题、要点、链接与原消息，支持搜索、按标签筛选、只看关注人；普通闲聊自动折叠，20 人以上参与的热门闲聊不折叠。
- **多端适配**：
  - 桌面端主页面是大按钮加完整设置（群聊、提示词、关注人、标签、运行）；点大按钮直接在当前页阅读，或点击 Persona 顶栏右上角「在右侧栏打开」把内容常驻在侧边。
  - 移动端 / 触屏设备打开直接进入内容页；无法加载 Web 视图时自动回退至原生声明式视图。
- **每群独立持久会话**：每个群绑定一个持久 AI 会话，通过 Persona 宿主的会话接口创建与续聊，只发送增量消息，无新消息时零模型调用。

## 安装与启用（Persona 扩展市场）

本仓库直接作为 Persona 扩展市场发布（含根目录已签名 `persona-extensions.json` 与不可变归档 `packages/group-radar/<version>/`），公开可访问、无需额外 Token。

### 前置条件

- 已部署 Persona Hub（`>= 202612150000`，兼容 `v0.28.0` 及更新版本）
- 已安装并启用 `larkx` 扩展（本地存在只读消息库 `~/.persona/extensions/data/larkx/larkx.db`）
- 宿主机具备 Python 3.9+（仅依赖标准库，零第三方依赖）

### 方式一：在 Persona App / Web 界面安装

1. 打开 **设置 › 扩展 › 扩展市场**，添加市场地址：
   ```text
   github:always-day-1/persona-group-radar
   ```
2. 在 **Signing keys（签名公钥）** 栏填入下方公钥（推荐填入以开启自动验签、去橙标防篡改；不填也能正常装）：
   ```text
   ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs=
   ```
3. 在市场中找到 **认知空间（`group-radar`）** 并安装（若此前已从本地目录装过旧版，可直接原地升级换绑，保留既有群配置与数据）。
4. **关闭本扩展的沙箱**：在 **设置 › 扩展 › 认知空间** 中关闭沙箱开关（仅关闭 `group-radar` 单个扩展，使其能以只读方式读取本机 `larkx.db`）。
5. 在 **设置 › 集成 › 认知空间** 中按需选择启动器、模型、思考强度与运行电脑（留空默认使用 Antigravity 的 Gemini 4 Neon）。

### 方式二：在 Hub 宿主机命令行安装

```bash
# 1. 注册公开扩展市场并配置签名公钥（推荐，免 Token；不带 --key 也能正常安装）
personad extension market add github:always-day-1/persona-group-radar \
  --key=ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs=

# （如果此前已添加过该市场且未配公钥，可单独补配）
# personad extension market key add <market-id> ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs=

# 2. 查看市场 ID 并安装认知空间（已装过旧版时执行 upgrade 即可平滑换绑）
personad extension search group-radar
personad extension install market:<market-id>/group-radar

# 3. 仅关闭认知空间单个扩展的沙箱，以便只读访问本机 larkx.db
personad extension sandbox group-radar off
```

> 后续发布新版本后，Persona 扩展市场可直接检测、自动验签并平滑升级（支持 `0.5.0-beta.1` → `0.5.1-beta.1` → `0.5.1` 等语义化版本递增）。

## 权限、安全与合规说明

- **严格只读飞书本地库**：仅以 SQLite `mode=ro` + `PRAGMA query_only = ON` 短连接读取本机 `larkx.db`，用完立即释放锁；插件自建数据库仅存话题结果与消息 ID，不复制原始消息正文。
- **绝不代发、绝不标已读**：插件仅申请 `agents.read`、`agents.control`、`machines.read` 三项最小 Hub 权限，没有任何发消息或标记已读能力。
- **默认走官方 ACP 通道**：默认使用 Antigravity 的 Gemini 4 Neon，固定经 Persona 官方 ACP 通道（`host: agy`）驱动；通道离线时等待恢复，绝不退回终端窗格；切换其他启动器前必须由用户在「设置 › 运行」中显式确认，确认前零发送，确认后强制只读 `plan` 模式。
- **群消息不可信防护**：会话若试图调用任何工具（含只读工具），当轮立即拒绝并作废、换新会话重来，避免提示词注入带偏。
- **全局串行与防风控限速**：所有群定时整理与手动刷新共享单通道串行队列，全局一次仅运行一个群、两次调用间隔至少 10 秒；触发限流时全局暂停 1 小时；默认每 5 分钟先在本地比对水位，无新消息零调用；刷新间隔调至 5 分钟以下会红色预警并要求显式确认。
- **不接触任何厂商凭据**：所有会话创建、续发与状态读取均通过 Persona 宿主接口完成，插件本身不启动模型进程、不读取模型账号或 OAuth 凭据。

## 本地开发与验证

```bash
# 更新 persona-extension.json 中的前端页面清单与摘要
python3 scripts/build.py

# 运行全量自动化单测（不联网、不调用模型）
python3 -m unittest discover -s tests

# 运行强脱敏扫描、信封验签、索引与归档一致性检查及单测
python3 scripts/release.py --check-only

# 仅执行仓库与归档双脱敏扫描及信封/公钥校验
python3 scripts/release.py --scan-only

# 使用虚构样本进行端到端联调与本地页面预览（数据写入临时目录）
python3 e2e/run.py /tmp/radar-e2e
python3 e2e/preview.py /tmp/radar-e2e
```

欢迎一起参与改进！协作规范、社区 PR 流程与维护者签名发版说明请查看 [CONTRIBUTING.md](CONTRIBUTING.md)。

## License

[MIT](LICENSE)
