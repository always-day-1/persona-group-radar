# 参与贡献（Contributing）

认知空间（Group Radar）目前处于 Beta 阶段，非常欢迎大家一起修 Bug、优化提示词和页面交互、或者补充新能力。

## 1. 公开仓红线（提交前必读）

本仓库为 **Public 公开仓库**，严禁在源码、测试、文档、归档包、PR 描述或 Git 提交元数据中出现任何敏感信息：

- **严禁私钥入仓**：发版用的 Ed25519 私钥 PEM 文件仅由维护者离线保管在仓库外（目录权限 `0700`、文件权限 `0600`），**绝不允许**把任何私钥文件、私钥片段、私钥 Base64 或助记词提交进仓库、测试样例、日志或 PR 描述。
- **禁止公司与内部标识**：严禁出现公司名称、内部域名、内网系统链接、内部项目或服务代号、企业工具私有地址、内部群名与真实同事姓名。
- **禁止个人与机器信息**：严禁出现企业邮箱、个人真实姓名、本机绝对路径、主机名、私有内网 IPv4/IPv6、真实飞书群/用户/应用 ID、Token、密钥、Cookie 或自动附加的共同作者签名尾注。
- **Git 提交身份**：提交代码前，请先在本仓库显式配置个人 GitHub 身份与公开 / noreply 邮箱，切勿沿用全局企业邮箱：
  ```bash
  git config user.name "<你的 GitHub 用户名>"
  git config user.email "<你的 GitHub ID>+<用户名>@users.noreply.github.com"
  ```

所有测试与联调样本均应使用完全虚构的人名、群名和 `example.com` / `example.org` / `example.net` 占位域名。

## 2. 社区贡献者协作流程（Fork & PR）

社区贡献者**不需要持有市场签名私钥**，也无需改动已签名的 `persona-extensions.json` 或历史归档包：

1. **Fork 并克隆仓库**（或创建功能分支）：
   ```bash
   git checkout -b feat/your-change
   ```
2. **修改代码**：
   - 后端与协议逻辑位于 `src/group_radar/`
   - 前端页面位于 `web/privileged/group-radar/`
   - 单元测试位于 `tests/`
   - 如果改动了 `web/privileged/group-radar/` 下任何文件，运行以下命令刷新 `persona-extension.json` 里的页面文件哈希：
     ```bash
     python3 scripts/build.py
     ```
   - 如涉及新增单元测试，请使用临时目录（`tempfile.TemporaryDirectory`）动态生成临时测试密钥，切勿把任何测试私钥写入仓库文件。
3. **运行本地验证**：
   ```bash
   # 全量单元测试（零外部依赖、不联网）
   python3 -m unittest discover -s tests

   # 强脱敏扫描与信封签名完整性校验
   python3 scripts/release.py --scan-only
   ```
   > 若本次 PR 未修改 `persona-extension.json` 的页面摘要，也可以直接运行完整发布门禁 `python3 scripts/release.py --check-only`；如修改了前端文件或清单字段，维护者会在合并后统一签发新版本。
4. **本地预览页面（可选）**：
   ```bash
   python3 e2e/run.py /tmp/radar-e2e
   python3 e2e/preview.py /tmp/radar-e2e
   # 在地址后加 ?host=app 可模拟移动端配色，加 ?dark=1 可切换深色模式
   ```
5. **确认提交邮箱干净后提 PR**：
   ```bash
   git log origin/main..HEAD --format="%H %an <%ae> | %cn <%ce> | %s"
   ```
   确认 author / committer 均为个人公开邮箱且 CI 全绿后提交 Pull Request。

## 3. 维护者签发新版本与市场签名

Persona 扩展市场采用**仓库内不可变归档 + Ed25519 信封签名**模式：每个版本打包为独立的 `packages/group-radar/<version>/group-radar-<version>.tar.gz`，根目录 `persona-extensions.json` 以 `{"payload":"...","signatures":[...]}` 信封封装并保留历史版本条目。

当前公开公示的签名公钥：

- **公钥**：`ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs=`
- **Key ID**：`5a1e5fc7e781b62f`

### 版本号规范

- 遵循 Persona `MAJOR.MINOR.PATCH` 或 `MAJOR.MINOR.PATCH-<prerelease>`（不支持 `+build` 元数据）。
- Beta 迭代示例：`0.5.0-beta.1` → `0.5.1-beta.1` → `0.5.1`。
- 版本号必须严格递增，禁止复用、修改或删除任何已发布版本的归档文件。

### 维护者离线签名发版命令

私钥须保存在仓库之外（例如 `~/.config/always-day-1/group-radar-market.pem`，目录 `0700`、文件 `0600`），脚本会自动拒绝位于仓库目录内的密钥路径：

```bash
# 方式 A：命令行传入私钥路径（可重复传 --sign-key 支持密钥轮换）
python3 scripts/release.py --version 0.5.1-beta.2 \
  --sign-key ~/.config/always-day-1/group-radar-market.pem

# 方式 B：通过环境变量指定私钥路径
GROUP_RADAR_SIGN_KEY=~/.config/always-day-1/group-radar-market.pem \
  python3 scripts/release.py --version 0.5.1-beta.2

# 仅重签现有索引（保留原始 payload 内容，适用于密钥轮换）
python3 scripts/release.py --sign-only \
  --sign-key ~/.config/always-day-1/old-key.pem \
  --sign-key ~/.config/always-day-1/new-key.pem
```

如果不传 `--sign-key` 且未设置 `GROUP_RADAR_SIGN_KEY`，脚本仍向后兼容输出未签名明文索引（适合本地演练；正式对外发版须带私钥签名）。发版脚本会自动串行执行以下门禁：

1. **版本与清单校验**：兼容读取旧版明文或签名信封索引，确保新版本严格递增；同步 `scripts/build.py` 与 `persona-extension.json`，校验前端 `web_bundle` 文件哈希。
2. **强脱敏门禁**：扫描全仓库文件、Git 暂存区与提交历史，命中任何私钥特征、敏感词、企业邮箱、内网 IP、本机路径、真实 ID 或共同作者尾注立即阻断。
3. **全量单测**：运行 `tests/` 下全部自动化测试用例（含信封签名、篡改拒签与无密钥兼容测试）。
4. **不可变归档打包**：拒绝覆盖已存在或已提交的历史版本归档；生成确定性压缩包 `packages/group-radar/<ver>/group-radar-<ver>.tar.gz`（包内剥离 `tags` / `icon` 字段，并同时写入 `persona-extension.json` 与 `persona-plugin.json` 以兼容旧版 Hub）。
5. **索引更新、Ed25519 签名与解包复验**：保留历史版本条目（`releases`），写入并签名 `persona-extensions.json`，随后立即执行 Ed25519 验签、归档解包一致性校验、包内入口可执行性检查及包内全文件脱敏复扫。
6. **最终复扫**：对更新后的整仓与全部归档再执行一次双脱敏复扫。

### 密钥轮换（Key Rotation）

如需轮换签名密钥，按 Persona 官方推荐流程操作：
1. 生成新密钥对（`personad extension keygen --out ~/.config/always-day-1/group-radar-market-new.pem`），先在 `README.md` 与 `CONTRIBUTING.md` 同步公示新公钥；
2. 使用旧、新双私钥签发过渡期索引（`--sign-key old.pem --sign-key new.pem`），让已有用户有时间通过 `personad extension market key add <market-id> <new-pubkey>` 信任新公钥；
3. 过渡期结束后仅用新私钥签名发布，用户随后可移除旧公钥。

合并到 `main` 前请运行 `python3 scripts/release.py --check-only --initial` 确认脱敏、信封验签、归档一致性与全量单测全部通过，并核验 `git log` 仅包含个人提交身份。**请勿修改或删除任何历史版本的归档目录。**
