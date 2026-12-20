# 迭代档案（接手先读这一页）

> 目的：让任何人——包括三个月后的自己——花十分钟就能搞清「现在是什么、为什么长这样、下一步做什么」。
> 阅读顺序：**本文件（为什么）** → [README](README.md)（怎么用） → [CHANGELOG](CHANGELOG.md)（改了什么） → [PRD](PRD-轻享-局域网文件共享.md)（边界在哪）。

## 0. 一页速览

| 项 | 值 |
|---|---|
| 产品 | 轻享 · 局域网文件共享 |
| 当前版本 | **v1.1.0**（2026-12-20 修订：界面/交互/文案优化，仅本地，未推 GitHub） |
| 形态 | 单个 exe + `data/` 目录，**免安装**，删文件夹即干净 |
| 技术栈 | Python 3.13 标准库 + 原生 HTML/JS/CSS，**零第三方依赖** |
| 构建 | `python -m PyInstaller 轻享-v1.1.0.spec --noconfirm`（PyInstaller 6.22.3，onefile，无控制台） |
| 源码规模 | `app.py` 4287 行，197 个函数/方法；前端 3 个文件 2048 行 / 约 105 KB（含内置二维码编码器） |
| 产物 | 项目根目录 `轻享-v1.1.0.exe` ≈ 9.0 MB（9,479,310 字节，md5 `f48b3098…`） |

## 1. 版本时间线

| 版本 | 日期 | 一句话 |
|---|---|---|
| **v1.0.0** | 2026-12-07 | 首个公开版本 |
| **v1.1.0** | 2026-12-12 | 国产 Linux 接入（`.desktop` + 永久免密 token）+ 批量建号 + 服务异常退出日志 |
| **v1.1.0 修订** | 2026-12-20 | 界面与交互优化（提案 P0/P1 落地）、模板版本戳修复、用户文案校对（仅本地，未推 GitHub） |

详见 [CHANGELOG](../CHANGELOG.md)。

开发期用过 1.0 ~ 1.3 的内部编号，**已全部停用**，仅作为过程留痕归档：

| 内部编号 | 日期 | 一句话 |
|---|---|---|
| 内部 v1.0.0 | 2026-12-03 | 单根共享、WebDAV 映射盘、账号权限、审计日志 |
| 内部 v1.1.0 | 2026-12-04 | 换共享目录不用手输路径（引入「预览 → 管理员确认 → 生效」） |
| 内部 v1.2.0 | 2026-12-07 | 便利化收口：托盘、程序内防火墙、本机免密、接入脚本、端口回退、日志轮转、VersionInfo |
| 内部 v1.2.1 | 2026-12-07 | 接入脚本可绑已有账号；修托盘幽灵图标与 `netsh`×托盘冲突 |
| 内部 v1.3.0 | 2026-12-07 | 二维码：手机扫码进管理页 |

详见 [docs/archive/CHANGELOG-内部迭代-2026.md](archive/CHANGELOG-内部迭代-2026.md)。
这些编号**不要**再用到对外版本上，否则与公开发布顺序冲突。

## 2. 关键决策（每条都有代价，别轻易推翻）

1. **只做单根，不做多根** —— 一个进程只共享一个目录。多根的复杂度（权限继承、路径映射、同事端多盘符）远超收益。详见 `docs/决策-共享目录入口.md`。
2. **换根必须管理员确认** —— 拖文件夹到图标上只是"请求"，真正生效要在网页点确认。理由是防止误拖把整个 D 盘共享出去。
3. **免安装优先** —— 因此拒绝：安装包、自动更新、AppData 落数据、回收站。能力用程序内实现替代（防火墙、托盘、重置密码）。
4. **密码三条腿** ——
   - 本机 `127.0.0.1` 回环免密即管理员（信任边界本就是"坐在这台电脑前的人"）；
   - 首启随机 8 位密码写 `data/初始密码.txt`，改密即删；
   - 三处重置出口：`--reset-password`、托盘菜单、设置页按钮。**不做强制改密**——忘记密码的代价不该由用户承担。
5. **防火墙按「程序路径」放行，不按端口** —— 端口自动回退/修改都不必重做规则，也少一整类"改端口后同事连不上"的排障。
6. **接入脚本默认绑真实账号，临时访客是特例** —— 长期同事用 24 小时临时账号是设计错误（内部迭代期间犯过，已纠正）。

## 3. 目录里每个文件为什么在（2026-12-07 清理后）

| 文件 | 角色 | 能删吗 |
|---|---|---|
| `app.py` | 主程序：HTTP 路由、WebDAV、SQLite、托盘、防火墙 | 否 |
| `templates/` | 前端三件套；**运行时会被释放到程序目录**，允许用户改文案 | 否 |
| `轻享.ico` | 构建用图标（程序内另有像素算法生成托盘图标） | 否，构建需要 |
| `version_info.txt` | exe 的版本元信息，右键属性靠它 | 否，构建需要 |
| `轻享-v1.1.0.spec` | PyInstaller 构建脚本 | 否，构建需要 |
| `停止共享.bat` | 兜底退出（托盘卡住时）：先 HTTP 优雅退出，10 秒后才强杀 | 否，spec 打包 + 用户兜底 |
| `本机-创建入口.bat` | 在桌面生成指向 `data\share` 的快捷方式 | 否，spec 打包 |
| `轻享-v1.1.0.exe` | 当前产物 | 可删，能重建 |
| `tests/qr_check.js` / `tests/qr_check.py` | 二维码编码器的正确性校验，改动算法后必须重跑 | 否，是唯一的算法回归防线 |
| `tests/test_access.py` | 接入文件（.desktop）与免密 token 语义回归，零依赖 | 否 |
| `README.md` / `CHANGELOG.md` / `PRD-*.md` / `LICENSE` | 使用说明、变更记录、需求边界、许可 | 否 |
| `docs/` | 决策记录、内部迭代归档、本轮提案与交接文档 | 否，是留痕主体 |
| `docs/优化提案-2026-12-20/` | 本轮界面优化提案（预览 HTML、预览图、实施说明） | 否，留痕 |
| `docs/交接-2026-12-20.md` | 本轮成果、决策与待办交接（**接手先看**） | 否 |
| `push-to-github.bat` | 推送到 GitHub 的辅助脚本（GBK+CRLF，已移入 LanShare 并修正路径） | 可删 |
| `.gitignore` / `.gitattributes` | 忽略构建产物与运行时数据；锁定 bat 为 CRLF | 否 |

**不进版本库、随时可删**：`build/` `dist/` `__pycache__/` `data/`（运行时生成）。

## 4. 有意识不做的（别当成遗漏来"补"）

| 不做 | 原因 |
|---|---|
| 安装包（Inno Setup 等） | 违背免安装；带来注册表、AppData、卸载器、更新链 |
| 自动更新 / updater | 绿色软件"换 exe、data 不动"天然平滑升级，updater 是自残 |
| PWA + Service Worker | SW 缓存会让"改了模板页面不更新"变成玄学 bug |
| 删除进回收站 | 物理删除是有意的产品取舍，靠权限控制而非事后恢复 |
| 首登强制改密 | 把安全成本转嫁给用户，且忘记密码无解 |
| 代码签名（暂缓） | 不增代码只增发布成本；要发给外部电脑时再一次性做（SignPath 开源可免费） |
| 二维码里编密码 / 编令牌 | 只编地址：密码进码 = 屏幕上的明文凭据；令牌进码 = 10 分钟后就失效的摆设 |

## 5. 本次清理记录（2026-12-07）

目录从 **62 MB 压到 9.5 MB**（其中 9.4 MB 是 exe 本体），删掉的全是可重建或可弃的东西。

| 已删 | 体积 | 为什么删 | 怎么恢复 |
|---|---|---|---|
| `build/` | 25 MB | PyInstaller 中间产物 | 重新构建 |
| `dist/` | 19 MB | 产物副本（内含旧 v1.2.0.exe） | 重新构建 |
| `__pycache__/` | 232 KB | Python 字节码缓存 | 自动重建 |
| `轻享-v1.1.0.exe` + `.spec` | 9.4 MB + 820 B | 被新版本取代 | 从历史备份 bundle 恢复后重打包 |
| `旧版归档-20261204.zip` | 9.2 MB | 内含一个早期 exe + 10 行日志 | 同上 |
| `data/` | 49 KB | 开发期残留：配置指向搬家前的旧路径 `E:\AIDraft\LanShare\...`，库内只有 1 个 admin 与 15 条测试日志，`share/` 为空 | 无需恢复，首次运行自动生成干净数据 |

**注意**：`data/` 是 exe 同目录的便携数据目录。删掉它等于重置账号、密码、日志与共享目录设置——这是清理开发机残留，不是给用户的操作建议。

**同时修掉一处隐患**：`本机-创建入口.bat` 原第 [1/3] 步会**无条件删除 `HKCU\Network` 下的 Z: 和 Y: 映射盘、清 `MountPoints2` 里含 8765 的项、并重启资源管理器**——不判断那是不是轻享自己的盘。已整段移除，脚本从 31 行压到 25 行，只做「建快捷方式 + 打开目录」。

**对外发布时的历史重置（2026-12-07 15:30）**

版本号统一为 **v1.0.0**（首个公开版本）后，git 历史被压成**一个初始提交**，旧的 `v1.0.0` / `v1.1.0` 两个 tag 已删除——否则对外会看到"版本号倒退"的怪历史。

完整旧历史（8 个提交 + 2 个 tag，含开发期每一步）并未丢弃，备份已随文档归档到项目内：

```
E:/workbuddytemp/AIDraft/LanShare/docs/archive/LanShare-历史备份-20261207.bundle   （159 KB）
```

恢复方式：

```bash
git clone "E:/workbuddytemp/AIDraft/LanShare/docs/archive/LanShare-历史备份-20261207.bundle" LanShare-history
```

迭代留痕的正文仍在 `docs/archive/CHANGELOG-内部迭代-2026.md` 与本文档，不依赖 git 历史。

**历史版本 exe 全部不再留二进制**：`v1.0.0`、`v1.1.0` 两个 git tag 都在，源码 + spec 可完整重建，二进制没有额外信息量。

### 2026-12-20 清理（交接前）

- `D:\lvsebianxie\人工测试\` 已清空（先打包备份为 `D:\lvsebianxie\人工测试-清空备份-20261220.zip`，原内容进回收站；目录本身保留为空）
- `dist\` 原有 9 个 exe → 只保留 2026-12-20 20:28 最新构建，复制到项目根目录 `轻享-v1.1.0.exe`（旧根 exe 进回收站）；`build\`、`__pycache__\`、`data\`（开发期残留）、`templates\.version` 一并回收
- 根目录散落轻享文档归入本项目：`LanShare-优化提案\` → `docs/优化提案-2026-12-20\`；校对表/文本对照/原型 HTML → `docs/archive\`；历史 bundle → `docs/archive\`；`push-to-github.bat` → 项目根目录（已把 `%~dp0LanShare` 改为 `%~dp0`）
- 根目录中与轻享无关的遗留项（任务栏修复、IME 备份、生成图等 10 项）经用户确认后移入回收站；`.workbuddy`（项目记忆）与 `.slidep` 保留
- 清理后 `E:\workbuddytemp\AIDraft\` 仅余 `LanShare\`、`.workbuddy\`、`.slidep\`

## 6. 重建与发布

```bash
# 1) 语法检查（两条都要跑，前端是纯 JS）
python -m py_compile app.py && node --check templates/app.js

# 2) 二维码算法回归（改了 app.js 的 QRMini 就必须跑）
python tests/qr_check.py          # 需要 pip install qrcode

# 2.5) 接入文件与 token 语义回归（零依赖，直接跑）
python tests/test_access.py

# 3) 打包
python -m PyInstaller 轻享-v1.1.0.spec --noconfirm

# 4) 冒烟测试（新目录，避免污染开发数据）
mkdir -p /tmp/qx && cp dist/轻享-v1.1.0.exe /tmp/qx/ && cd /tmp/qx
LANSHARE_NO_BROWSER=1 ./轻享-v1.1.0.exe --silent &
curl -s http://127.0.0.1:8765/api/session   # 看 version / local_admin / first_run
curl -s http://127.0.0.1:8765/api/firewall  # 看 exact / present
curl -s -X POST -H "Content-Type: application/json" -d '{}' http://127.0.0.1:8765/api/shutdown
```

发布前必须确认：版本号三处同步（`app.py:VERSION`、`version_info.txt`、spec 的 `name=` 与文件名）。

## 7. 踩过的坑（别再踩第二次）

1. **托盘消息循环 + 请求线程里 spawn `netsh` = 稳定返回 5（拒绝访问）**。禁托盘（`LANSHARE_NO_TRAY=1`）则完全正常。现在改成"启动时探一次 + 缓存"，请求路径不碰 netsh。
2. **`CREATE_NO_WINDOW` 下调 `netsh advfirewall` 同样返回 5**。窗口型程序里不要用它隐藏子进程。
3. **窗口程序（`console=False`）的异常会静默消失**，用户只看到"双击没反应"。所有启动阶段异常必须写 `data/server.log` 并 `MessageBox`。
4. **`taskkill /F` 会留下幽灵托盘图标**（通知区不会立刻回收死进程的图标）。所以 `停止共享.bat` 先发 HTTP 优雅退出。
5. **bat 必须 GBK + CRLF**，UTF-8 会让中文提示变乱码；`.gitattributes` 已锁 `*.bat text eol=crlf`，但编码仍需手工保证。
6. **便携数据目录是双刃剑**：用户把 exe 留在"下载"里，清下载就丢了账号与共享文件。程序会做一次路径体检提示，但不自动迁移（搬运行中的 exe 是自找麻烦）。
7. **`localStorage` 不跨端口共享**，所以会话走 Cookie（`ls_token`，`SameSite=Strict`），不要改回 localStorage。
8. **`python-qrcode` 默认会做"模式分段优化"**：`http://192.168...` 会被拆成 Byte(`http`) + Alphanumeric(`://192...`) 两段，矩阵与单段 Byte 实现自然不同。做逐模块比对时必须 `add_data(url, optimize=0)`。
9. **`python-qrcode` 会给余位（remainder）也套掩码**，规范要求余位保持亮。这不会影响扫码，但会让"逐模块全等"失败；比对时要把余位单列出来。
10. **QR 格式信息容易写反**：`setFunctionModule(x, y)` 之类 API 的第一个参数常是**列**。第一副本沿列 8 上段 + 行 8 左段，两处副本都要写（每处 15 位）——这两个错都是靠 `tests/qr_check.py` 抓出来的，肉眼完全看不出。
11. **改动前先立可回滚基线**：v1.1.0 迭代期间，为排查 gvfs 挂载问题反复改 `send_dav_challenge`/`dav_options`，几次"改坏→回滚"，还踩了 `git safe.directory` 权限坑（跨用户目录 clone 会报 `dubious ownership`，先 `git config --global --add safe.directory <path>`）。教训：任何协议/认证类改动，先确认 `git log` 干净、`git diff` 可一键看清，再动手；宁可先提交一个"起点"也不空手改。
12. **跨系统联调先网络后协议**：Windows 服务器 + UOS 客户端的联调里，"连接超时"与"认证报错（Message Corrupt）"两种现象混在一起，来回排查走了弯路。铁律：先 `ping`/`curl` 确认网络层通，再谈认证与协议层——"连不上"和"连上了但握手失败"是完全不同的两类问题，不要混着修。

13. **模板版本戳曾只比版本号**：改了模板不升版本号时旧模板不会被覆盖，新界面永远不生效（换了 exe 也没用）。现使用 `版本|内置模板hash|磁盘基线hash` 三段戳（`app.py:_sync_templates`），内容变了就自动同步；用户手工改过的模板会被识别并保留。
14. **改文案要同时看 `app.js`**：`welcomePwTip`、`welcomeFwHint`、`fwHint`、`scriptLongHint`、`autoHint`/`btnAuto` 等 HTML 默认文字会被 JS 运行时覆盖；只改 HTML 看不到效果。
15. **浏览器可视化编辑器导出的 HTML 会注入脏标记**：每个标签多出 `data-page-node-id` / `data-pnid-children`，并重排 `required=""`、自闭合标签与换行；还会带入 U+200B 零宽空格。同步用户改动前必须先清洗再比对，不要整文件覆盖。
16. **GET/POST 路由位置不能放错**：`/api/browse-dirs` 曾误放进 `_post()` 导致 404；后又误插进 `check_csrf()` 函数体（引用未定义 r）。GET 路由放 `_get()` 的 404 之前，POST 放 `_post()`；`check_csrf()` 必须保持干净。
17. **拖拽上传要挂 document 级并 preventDefault**：只绑表格区时，有文件后表格变矮，拖出去浏览器会直接打开 PDF；document/window 级 `dragover`/`drop` 也要拦。
18. **测试注意环境代理**：本工具链里 `HTTP_PROXY` 存在时 Python 访问 `192.168.x` 会走代理返回 502；用 `urllib.request.ProxyHandler({})` / `NO_PROXY="*"` 绕开。

## 8. 下一步（按性价比排序）

1. **`app.js` 硬编码文案待改**（用户已知，待发截图）：`welcomePwTip`、`welcomeFwHint`、`fwHint`、`scriptLongHint`、`autoHint`/`btnAuto`。
2. **GitHub 推送待用户确认**：本地已 commit，未 push；`push-to-github.bat` 已移入项目根目录。
3. **代码签名**：真要发给外部电脑再做，SignPath 开源项目可免费。
4. 日志按天切分（现在是 2 MB 轮转 1 份）。
5. 移动端顶部常驻条：「当前共享 D:\项目 · 27 个文件」，减少共享错目录这类事故。
