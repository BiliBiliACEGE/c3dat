# c3dat — Construct 3 资源包（assets.dat）工具箱

[**English**](README.en.md)

通用 Construct 3 资源包拆包 / 打包 / 替换 / 校验工具。自动识别头部字段、目录条目布局、
blob 段总长度字段，不依赖某个具体游戏。**同一份代码，既能命令行用，也能直接双击打开图形界面。**

```
c3dat/
├─ c3dat.py                 核心 + 命令行入口（也是 GUI 启动器）
├─ c3dat_gui.py             PySide6 图形界面（只做渲染，不含格式逻辑）
├─ icon/                    应用图标（c3dat.png + c3dat.ico）
├─ tools/make_icon.py       图标生成脚本（改配色后重新运行即可）
├─ build_exe.ps1            一键打包成单文件 exe
├─ tests/fixtures/baseline/ 格式基准样本（头+目录区完整、payload 截短）+ manifest
└─ test/
   ├─ assets.dat            测试用真实包（256 MB）
   ├─ test_alignment.py     GUI/CLI 功能对齐测试
   └─ test_updata.py        updata 的 OK/WARN/FAIL 分支测试
```

## 安装

```bash
pip install PySide6        # 只有图形界面需要；纯命令行用不到
# 可选：打包成单个 exe（Windows）
pip install pyinstaller
powershell -File build_exe.ps1    # 或：pyinstaller --noconfirm --onefile --windowed
                                 #      --name c3dat --icon icon/c3dat.ico
                                 #      --add-data "icon/c3dat.png;icon"
                                 #      --add-data "tests/fixtures/baseline;tests/fixtures/baseline" c3dat.py
```

打包后的 `dist/c3dat.exe` 双击直接打开图形界面（带 c3dat 图标），带子命令
（如 `c3dat.exe info x.dat`）在终端里也能正常使用，基准样本已内置，`updata` 随处可用。

图标在 `icon/` 目录（`c3dat.png` + `c3dat.ico`），由 `tools/make_icon.py` 生成，
改配色或形状后重新运行 `python tools/make_icon.py` 即可。

## 两种用法

| 方式 | 命令 |
| --- | --- |
| 图形界面 | `python c3dat.py`、`python c3dat.py --gui` 或 `python c3dat_gui.py` |
| 命令行 | `python c3dat.py <子命令> ...` |

## 子命令 ↔ GUI 页面对照

| 子命令 | GUI 位置 | 说明 |
| --- | --- | --- |
| `info` | 「信息」页 | 解析结构、自动识别布局、条目表、十六进制头、导出 JSON、导出所选条目 |
| `unpack` | 「拆包」页 | 解出全部文件 + `manifest.json` |
| `pack` | 「打包」页 | 从拆包目录原样重建，可 `--check` 对照原包 |
| `replace` | 「替换」页 | 只替换部分条目，其余 payload 原样流式拷贝 |
| `verify` | 「校验」页 | 对比两个包，列出变化条目 |
| `dump-hex` | 「信息」页 → 十六进制头 | 打印文件头部 |
| `updata` | 工具栏 → 检查格式兼容性 | 基准样本回归门禁 |
| `make-fixture` | 同上对话框里的「重新生成基准样本」 | 用新版本导出的包刷新基准 |

GUI 的每个按钮都只是把参数交给 `c3dat.core_*()`，再渲染返回的 `CommandResult`，
所以 GUI 与 CLI 调用的是同一套核心函数，行为完全一致。

## 常用命令

```bash
# 看包结构
python c3dat.py info test/assets.dat

# 拆包 / 打包（字节级一致）
python c3dat.py unpack test/assets.dat -o extracted --force
python c3dat.py pack extracted -o assets.new.dat --check test/assets.dat --hash

# 只替换 index.html
python c3dat.py replace test/assets.dat -o assets.new.dat --set index.html=new.html --check test/assets.dat

# 对比两个包
python c3dat.py verify a.dat b.dat --hash

# 格式兼容性自检（CI 门禁：FAIL 时退出码 1）
python c3dat.py updata
python c3dat.py updata --remote --baseline-version 506

# 用新版本导出的包刷新基准样本，再自检
python c3dat.py make-fixture new_assets.dat
```

命令行输出的大小以**精确字节数**为主、带单位值为辅，例如：

```
文件      : assets.dat  (256,416,147 字节，244.54 MB)
最大条目  : images/shared-0-sheet1.webp (4,502,618 字节，4.29 MB)
```

## 格式兼容性检查（updata）

对应 `检查格式变化.txt` 的建议，输出三档：

* **OK** — 基准样本解析结果与 `manifest.json` 完全一致，无 warning，退出码 0。
* **WARN** — 解析成功但出现新 warning，或 `--remote` 探测到编辑器有更新版本。
* **FAIL** — 解析抛异常，或条目数 / 布局 / 条目名与基准不一致，退出码 1。

`--remote` 从 `editor.construct.net` 首页的 `<base href="rNNN-x/">` 读取最新版本号
（直接 HEAD `/rNNN/main.js` 现在对部分环境返回 403/404），读不到时退回 HEAD 探测。
探测结果是**提示性**的：不会把 WARN 升级成 FAIL，也不会让 CI 因网络问题失败。

`tests/fixtures/baseline/assets.dat` 约 30 KB：头部和目录区与真实包完全一致，
每个条目的 payload 截成 8 字节（`build_manifest` 记录的条目名 / 顺序 / 前缀字节都是真的），
所以布局变化、条目增减、warning 变化都能被捕捉到，仓库体积却很小。

## 大小显示说明

界面里的大小按 **1024 进制**显示（1 KB = 1024 字节，1 MB = 1024 KB），保留两位小数。

这与 **Windows 资源管理器的进制完全相同**，差别只在取整方式：

| 同一个文件（123,415 字节） | 显示 |
| --- | --- |
| Windows 资源管理器列表 | `120 KB`（截断取整） |
| Windows 属性 → 详细信息 | `121 KB`（四舍五入取整） |
| **本工具 GUI / CLI** | **`120.52 KB`**（保留两位小数） |

三者换算规则一致，**精确字节数始终相同**；Windows 自己的列表与属性两处显示就不一致，
本工具只是保留了更多精度而已。核对大小请以文件属性里的**精确字节数**为准。

> 注：表格中「大小」列显示的是带单位的可读值（便于快速比较量级），
> 如需精确字节数，可看命令行输出或文件属性。

## 设计要点

* 目录条目里大小通常存两份（`size` / `size2`），打包时同时更新；两者不等（压缩包）时默认保留
  `size2`，`--sync-size2` 强制同步。
* blob 段头里的 payload 总长度按实际总量重写。
* 条目前缀里的未知字段按原字节保留，只改 offset / size / size2。
* 全程流式处理，几百 MB 到几 GB 的包都不会一次性读进内存；GUI 里较重的操作跑在后台线程。
* 所有入口共用同一套核心函数，错误提示、退出码、产物字节完全一致。

## 免责声明

* 本工具仅供技术研究、学习与交流使用，不构成任何商业授权或使用许可。
* Construct 3 及 `assets.dat` 相关资源、格式与文档的版权归 Construct 3 官方或原作者所有。
  请**仅处理你拥有合法权利的资源**，不得用于侵犯版权、破解、盗用或任何商业用途。
* 本工具仅按 `c3ab` / `fdir` 公开格式做拆包 / 打包 / 校验，**不破解、不绕过任何保护机制**，
  也不对资源内容做任何篡改或再分发。
* 因使用本工具而产生的任何数据丢失、文件损坏或法律纠纷，作者不承担任何责任。
* 使用本工具的风险由使用者自行承担，请在充分了解后果的前提下谨慎操作，并自行做好数据备份。
