# 第一次开源：把 dsh-fusion360-bridge 发到 GitHub 和插件市场

这份指南写给第一次开源的人。按顺序做即可，全程只需要一个 GitHub 账号；npm 账号是可选的（但想出现在
DeepSeek Harness 的「插件市场 / Discover」里就需要，见第 5 节）。

仓库里已经准备好的东西：`package.json`、`cordis.patch.yml`、`index.js`、`lib/`、`addin/`、
`locale/`、`test/`、`docs/`、`LICENSE`、`README.md`、`SECURITY.md`、`.github/`、`.gitignore`。
只需要替换占位符、推上去、发布。

---

## 1. 先在 GitHub 上建一个空仓库

1. 登录 https://github.com ，右上角 **+** → **New repository**。
2. 填：
   - **Repository name**：`dsh-fusion360-bridge`
   - **Description**：`DeepSeek Harness plugin that drives Autodesk Fusion 360 (Windows)`
   - 可见性选 **Public**
3. **不要**勾选 “Add a README / .gitignore / license”（我们本地已经有了）。
4. 点 **Create repository**。创建后页面上会显示仓库地址，形如
   `https://github.com/<你的用户名>/dsh-fusion360-bridge.git`。

## 2. 把本地代码推上去

在本插件目录里执行（把 `<你的用户名>` 换成你的 GitHub 用户名）：

```powershell
cd C:\Users\11870\Documents\deepseek-harness\default-workspace\dsh-fusion360-bridge

git remote add origin https://github.com/<你的用户名>/dsh-fusion360-bridge.git
git branch -M main
git push -u origin main
```

首次 push 会要求登录 GitHub：

- 用浏览器登录授权即可；或者
- 用 Personal Access Token 当密码：GitHub 右上角头像 → **Settings** → **Developer settings** →
  **Personal access tokens** → **Tokens (classic)** → **Generate new token**，勾选 `repo`，
  把生成的 token 粘贴到密码位置（token 只显示一次，别泄露）。

推完刷新仓库页面，应该能看到所有文件。

## 3. 替换占位符 `<you>`

`package.json` 里有三处占位符（`repository` / `homepage` / `bugs`），改成你的仓库地址：

```json
"repository": { "type": "git", "url": "https://github.com/<你的用户名>/dsh-fusion360-bridge" },
"homepage": "https://github.com/<你的用户名>/dsh-fusion360-bridge#readme",
"bugs": { "url": "https://github.com/<你的用户名>/dsh-fusion360-bridge/issues" }
```

改完提交并推送：

```powershell
git add package.json
git commit -m "chore: point repository metadata at GitHub"
git push
```

## 4. 打第一个版本 / 发 Release（可选但建议）

```powershell
git tag v0.2.0
git push origin v0.2.0
```

然后 GitHub 仓库页 → **Releases** → **Draft a new release** → 选 `v0.2.0` → 标题写 `v0.2.0` →
描述里贴更新内容 → **Publish release**。

别人可以直接从仓库安装（不用等 npm）：

```powershell
dsh plugin add https://github.com/<你的用户名>/dsh-fusion360-bridge
```

## 5. 发布到 npm（想上插件市场就必须做）

为什么必须：DSH 的 Discover 索引只收录**已发布到 npm 且版本已知**的插件；只放 GitHub 的话，
别人要手动敲仓库地址安装，也不会出现在索引里。

1. 注册 https://www.npmjs.com/signup （免费）。
2. 登录并发布：

```powershell
npm login          # 输入用户名/密码/邮箱验证码
npm publish --access public
```

3. 验证：

```powershell
npm view dsh-fusion360-bridge version
```

名称如果被占用，可以改用带 scope 的名字，例如 `@你的名字/dsh-fusion360-bridge`，同时把
`package.json` 的 `name` 改掉再发布。

发布之后别人安装就是：

```powershell
dsh plugin --profile web add dsh-fusion360-bridge
```

## 6. 怎么进入「插件市场 / Discover」

先说结论：**发布 npm 不会自动上架任何市场**，需要两步人工登记。

### 6.1 社区精选列表（dshmarket、awesome-dsh-plugin.com 的来源）

- 列表仓库：https://github.com/awesome-dsh-plugin/awesome-dsh-plugin
- 上架方式：去这个仓库提一个 **Pull Request**，在 `README.md` 对应分类（一般放
  `## Tools & Capabilities` 或 `## Development & Runtime`）加一行，格式：

```markdown
- [<你的用户名>/dsh-fusion360-bridge](https://github.com/<你的用户名>/dsh-fusion360-bridge) - Drives Autodesk Fusion 360 from DeepSeek Harness: ...
```

- 要求：能用 `dsh plugin add` 安装、描述属实、放在正确分类。合并后站点和 dshmarket 通常一天内自动收录。
- 详细评审标准见仓库里的 `contributing.md`。

### 6.2 DeepSeek Harness 自带的 Discover 索引

DSH 0.2.1+：打开 **插件（Plugins）→ 发现（Discover）→ 索引源（Index sources）**，添加：

```
https://cdn.jsdelivr.net/npm/dsh-plugin-catalog/index.json
```

这是上面那份精选列表的 npm/CDN 镜像索引；添加后 Discover 和 `plugin_market` 工具就能搜到列表里的
所有插件（包括你的）。你的插件进入该索引的条件同样是：在 awesome-dsh-plugin 的 PR 被合并。

### 6.3 可选：Autodesk App Store

需要按 Autodesk 的插件审核流程提交，周期长；GitHub + npm 路线已经够用，可以以后再考虑。

## 7. 以后每次发新版

```powershell
# 1. 改 package.json 的 version（例如 0.2.0 -> 0.2.1）
npm pack --dry-run        # 检查要发布的文件清单
npm test                  # 本地测试必须过
git add -A
git commit -m "chore: release v0.2.1"
git push
npm publish --access public
git tag v0.2.1
git push origin v0.2.1
```

## 8. 别人提 Issue 时

- 仓库已经带 `.github/ISSUE_TEMPLATE/bug_report.yml`，会强制问版本 / 系统 / 复现步骤 / 日志。
- 安全问题请走 `SECURITY.md` 里的私下渠道，不要发公开 Issue。
- 回复时优先给「验证命令 + 期望输出」，能大幅减少来回。

## 9. 常见坑

| 坑 | 现象 | 处理 |
| --- | --- | --- |
| 忘改 `<you>` | 插件页链接指向一个不存在的仓库 | 第 3 步；改完重新 commit + push |
| 仓库不是 Public | 别人装不了、PR 也看不到 | GitHub 仓库 Settings 里改成 Public |
| npm 包名被占 | `npm publish` 报 403 | 换 `@你的名字/...` 并同步改 `package.json` 的 name |
| 忘了 push tag | Release 页面没有版本 | `git push origin v0.2.1` |
| 用带 BOM 的 UTF-8 写 `.py` | Fusion 里报 `SyntaxError: invalid non-printable character U+FEFF` | Python 文件存成 **UTF-8 无 BOM**（PowerShell 用 `-Encoding ascii` 或 `utf8NoBOM`） |
| 本地改完没装 | 改动没生效 | `dsh plugin add <本地路径>` 重新安装，或重启 DSH |
