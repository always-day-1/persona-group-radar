# 参与贡献（Contributing）

认知空间（Group Radar）目前处于 Beta 阶段，非常欢迎大家一起修 Bug、优化提示词和页面交互、或者补充新能力。

## 1. 公开仓红线（提交前必读）

本仓库为 **Public 公开仓库**，严禁在源码、测试、文档、归档包、PR 描述或 Git 提交元数据中出现任何敏感信息：

- **禁止公司与内部标识**：严禁出现公司名称、内部域名、内网系统链接、内部项目或服务代号、企业工具私有地址、内部群名与真实同事姓名。
- **禁止个人与机器信息**：严禁出现企业邮箱、个人真实姓名、本机绝对路径、主机名、私有内网 IPv4/IPv6、真实飞书群/用户/应用 ID、Token、密钥、Cookie 或自动附加的共同作者签名尾注。
- **Git 提交身份**：提交代码前，请先在本仓库显式配置个人 GitHub 身份与公开 / noreply 邮箱，切勿沿用全局企业邮箱：
  ```bash
  git config user.name "<你的 GitHub 用户名>"
  git config user.email "<你的 GitHub ID>+<用户名>@users.noreply.github.com"
  ```

所有测试与联调样本均应使用完全虚构的人名、群名和 `example.com` / `example.org` / `example.net` 占位域名。

## 2. 日常协作流程（Fork & PR）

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
3. **运行本地验证**：
   ```bash
   # 全量单元测试（零外部依赖、不联网）
   python3 -m unittest discover -s tests

   # 完整发布前检查（脱敏扫描 + 历史归档不可变校验 + 索引一致性 + 全量单测）
   python3 scripts/release.py --check-only
   ```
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

## 3. 发布新版本与更新市场索引

Persona 扩展市场采用**仓库内不可变归档发布**（Repository Archive Publication）模式：每个版本打包为独立的 `packages/group-radar/<version>/group-radar-<version>.tar.gz`，并同步更新根目录 `persona-extensions.json`。

### 版本号规范

- 遵循 Persona `MAJOR.MINOR.PATCH` 或 `MAJOR.MINOR.PATCH-<prerelease>`（不支持 `+build` 元数据）。
- Beta 迭代示例：`0.5.0-beta.1` → `0.5.0-beta.2` → `0.5.0`。
- 版本号必须严格递增，禁止复用或覆盖任何已发布版本的归档文件。

### 一键发版命令

```bash
# 指定新版本号并自动完成全套发版流程
python3 scripts/release.py --version 0.5.0-beta.2
```

如果不传 `--version`，脚本会读取 `scripts/build.py` 中的 `VERSION` 常量执行发版。脚本会自动串行执行以下门禁：

1. **版本与清单校验**：校验语义化版本号，同步 `scripts/build.py` 与 `persona-extension.json`，校验前端 `web_bundle` 文件哈希与安全规则。
2. **强脱敏门禁**：扫描全仓库文件、Git 暂存区与提交历史，命中任何敏感词、企业邮箱、内网 IP、本机路径、真实 ID 或密钥立即阻断。
3. **全量单测**：运行 `tests/` 下全部自动化测试用例。
4. **不可变归档打包**：拒绝覆盖已存在或已提交的历史版本归档；生成确定性压缩包 `packages/group-radar/<ver>/group-radar-<ver>.tar.gz`（包内剥离 `tags` / `icon` 字段，并同时写入 `persona-extension.json` 与 `persona-plugin.json` 以兼容旧版 Hub）。
5. **解包复验**：在临时目录解压新建归档，对包内全部文件重新执行脱敏扫描、权限检查（`bin/group-radar` 可执行）和清单一致性校验。
6. **索引更新与校验**：自动计算归档 `sha256` 与 `size`，更新根目录 `persona-extensions.json`（`market_version: 1`），把 `tags` 写入目录条目并校验索引与包内清单 100% 一致。

完成后将源码变更、新建的 `packages/group-radar/<ver>/group-radar-<ver>.tar.gz` 以及更新后的 `persona-extensions.json` 一起提交 PR，合并到 `main` 即完成发布。**请勿修改或删除任何历史版本的归档目录。**
