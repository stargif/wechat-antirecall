# keeptip-content 的实现（微信 4.2.0 / 4.2.1，arm64）

## 为什么只改字节做不到

撤回解析函数的产物只有两样：删哪条（`+0x1c8`）和提示文案（`+0x1d0`）。文案直接来自服务端 XML 的
`replacemsg`，原消息正文不在其中。要在提示里显示原文，必须有新代码：收到消息时记下摘要，撤回时改写提示。

## 补丁点

原始 arm64 切片 SHA-256：`9e437ad6b0ff077137655058a318cee417cb32926e3a8b19be81714d816c3f48`

| 地址 | 内容 |
|---|---|
| `0x4667638` | `str x0` → `str xzr`，把 `newmsgid` 清零（即 `keeptip`） |
| `0x2db8` | 在 Mach-O 头部空白区追加 `LC_LOAD_WEAK_DYLIB @loader_path/libwxar_tip.dylib` |
| `0x10` | `ncmds` 99 → 100，`sizeofcmds` 0x2d98 → 0x2dd0 |
| `0x16e00` | 头部空白区里的两段小桩 |
| `0x4666ba4` | 解析函数 `0x4666c28` 的唯一调用点，改为 `bl` 桩 1 |
| `0x4612e90` | Message 终结器入口，改为 `b` 桩 2 |

全部是等长替换，由 `runtime/gen_patch.py` 生成。写入顺序是 桩 → load command → 头 → 跳转，中途中断也不会留下畸形的头。

桩从 `0x9e27f00 / 0x9e27f08` 取函数指针，为 0 就走原逻辑，所以模块缺失时等同 `keeptip`：

```
adrp x16, slot@PAGE
ldr  x16, [x16, slot@PAGEOFF]
cbz  x16, 1f
br   x16
1:   原逻辑
```

这两个槽在 `__DATA` 末尾的零填充空洞里：最后的 `__common` 止于 `0x9e24c68`，段到 `0x9e28000`。
不需要可执行内存，运行时也不改代码。

## 结构体字段

| 对象 | 偏移 | 含义 | 代码依据 |
|---|---|---|---|
| Message | `+0x0C` / `+0x10` | 类型 / 子类型 | `0x4612884` |
| Message | `+0x48` | 发送者 | `0x461237c` |
| Message | `+0xF8` | 服务器消息 ID | `0x457b900` |
| Message | `+0x130` | 正文 | `0x4666a3c`、`0x4543f50` |
| Message | `+0x100` / `+0x114` | 排序号 / 时间（秒） | `0x4611d34`、`0x4611d40` |
| Message | `+0x258` | 是否已终结 | `0x4612e90` |
| 撤回对象 | `+0x1A8` | 类型串 `revokemsg` | `0x4666e90` |
| 撤回对象 | `+0x1C8` / `+0x1D0` | `newmsgid` / 提示文案 | `0x4667638`、`0x46676cc` |

字符串都是系统 libc++ 的 `std::string`，微信与模块共用同一份 libc++。

## 模块做了什么

1. 微信加载 `wechat.dylib` 时，核对 LC_UUID 和两处跳转字节，都符合才写入函数指针。
2. 终结器之后：按「服务器 ID → 类型 + 摘要」记进内存，最多 10000 条，文字最多 100 字。
3. 解析函数之后：从 XML 里取 `newmsgid` 查表，查到就改写 `+0x1d0`，并附上隔了多久撤回（通知时间减原消息时间，只在第一次算）。
   自己撤回的不改文案。
4. 通知成型后：把撤回通知的时间和排序号换成原消息的，让提示排在原消息下面（见下）。

### 提示的位置

`newmsgid` 清零后，微信走「没找到原消息」的分支（`0x3135fcc`）：新建一条系统消息，时间 `+0x114` 和排序号 `+0x100`
直接抄自撤回通知，于是提示落在撤回那一刻。排序号 = 时间 × 1000 + 同一秒内的序号，插入时不会重算。

所以模块在终结器之后，把撤回通知的时间改成原消息的时间，排序号改成 `时间 × 1000 + 999`：一定排在原消息之后、
下一秒的消息之前。查不到原消息、时间倒挂、相隔超过 7 天时不动。

摘要会去掉换行、控制字符和零宽字符，`<` `>` 换成全角，避免被当成标记。日志只有计数，没有聊天内容：

```bash
/usr/bin/log show --last 10m --predicate 'subsystem == "wxar.tip"'
```

`active` 表示已启用；`revoke hit=1 changed=1` 表示查到原消息并改写了提示；`moved back N s` 表示提示往回挪了 N 秒。

## 已知限制

- 只认本次启动后收到或加载过的消息。
- 同一秒内连发多条时，提示排在这一秒的最后一条下面。
- 沙盒版（App Store）重签名后，系统会拒绝它访问腾讯的 app group 容器。

## 测试

```bash
clang++ -std=c++17 -DWXAR_NO_INIT runtime/test_tip.cpp -o /tmp/test_tip && /tmp/test_tip
```

端到端测试的用法写在 `runtime/e2e.cpp` 开头。它加载打过补丁的 `wechat.dylib`，用微信自己的代码构造消息和撤回通知，
不登录、不联网。


---

# 附录：4.2.1（构建号 270627）适配记录

2026-12-09 微信更新到 **4.2.1（270627，App Store 版）**。地址和布局都重新定位了，
`runtime/wxar_tip.cpp` 也改成了按 `LC_UUID` 认构建号。4.2.1 新加的加载器会拒绝 `wechat.dylib`
上不认识的依赖，所以这个构建号的模块改由**主程序**加载（见下文）。

## 地址与布局差异

| 项 | 4.2.0（270416） | 4.2.1（270627） |
|---|---|---|
| arm64 切片 SHA-256 | `9e437ad6…` | `9c87a1b6…` |
| LC_UUID | `EB2BC553…` | `4C4C4441 55553144 A1095A86 A87DBF95` |
| 解析函数入口 | `0x4666c28` | `0x41320a8` |
| 唯一调用点（桩 1 改写处） | `0x4666ba4` | `0x4132040` |
| `revokemsg` 分支（静默点） | `0x4666e98` | `0x4132260` |
| `newmsgid` 写入（keeptip 点） | `0x4667638` | `0x4132638` |
| Message 终结器（桩 2 改写处） | `0x4612e90` | `0x40deefc` |
| 桩 / 原始入口 | `0x16e00 / 0x16e20 / 0x16e30` | `0x14000 / 0x14020 / 0x14030` |
| `__DATA` 槽 | `0x9e27f00 / 0x9e27f08` | `0x8a3b000 / 0x8a3b008` |
| load command 追加位置 | `wechat.dylib` 的 `0x2db8` | 主程序 `Contents/MacOS/WeChat` 的 `0x1418`（VA `0x100001418`） |

4.2.1 把 Message 里 `0x48` 之后的字段整体前移了 `0x18` 字节（`0x48` 之前没动）：

| 字段 | 4.2.0 | 4.2.1 |
|---|---|---|
| 类型 / 子类型 | `0x0C / 0x10` | 同左 |
| 发送者（std::string） | `0x48` | 同左 |
| 服务器消息 ID | `0xF8` | `0xE0` |
| 排序号 | `0x100` | `0xE8` |
| 时间（秒） | `0x114` | `0xFC` |
| 正文（std::string） | `0x130` | `0x118` |
| 已终结标志 | `0x258` | `0x240` |
| 扩展信息 | `0x220` | `0x208` |

撤回对象（类型 `+0x1A8`、`newmsgid +0x1C8`、提示文案 `+0x1D0`）两个版本一致。

终结器靠结构特征定位：全切片里唯一「读 `[x0,#0x240]` → `orn` 掉 `w1`（force）→ 不满足就跳过」的函数
（`0x40deefc`），并且会通过 `[x0,#0x208]` 的虚表槽 `+0x18` 回调解析函数。旧指纹
`086049391f0500712008407a` 在 4.2.1 里已经不存在。

`runtime/e2e.cpp` 在打过补丁的副本上（`WXAR_BUILD=270627`）全部通过，说明补丁字节和模块逻辑本身没问题。

## 4.2.1 的模块为什么改由主程序加载

### 现象

照 4.2.0 的做法把 load command 加在 `wechat.dylib` 上，**微信启动约 1 秒后退出，退出码 255**：

| 装法 | 结果 |
|---|---|
| 只打 `keeptip`（改 1 字节） | 正常启动 |
| 全套补丁 + 放一个只有 `int x;` 的假模块 | **退出 255** |
| 全套补丁 + 模块文件缺失 | 正常启动 |
| 全套补丁 + 放 `libwxar_tip.dylib`（正式模块） | **退出 255** |
| 只打 `keeptip`，额外放一个模块文件（不加 load command） | 正常启动 |

模块的构造函数根本没执行。可同一个 `wechat.dylib` 用普通 `dlopen` 加载（`runtime/e2e.cpp`）完全正常。

### 原因

4.2.1 的主程序只链接了 `Frameworks/ld/libwxld.dylib`，入口是它的 `LdMain`。这是微信新加的加载器
（源码路径里叫 `wcdy_wrapper` / magicdy，支持热更新），`Frameworks/` 下的同名小库只是桩，
真正的 `Resources/wechat.dylib` 由它来加载。加载前它会自己把 `wechat.dylib` 的依赖整理一遍，
不在它清单里的库直接判失败，`LdMain` 返回 -1，于是退出码是 255。

失败原因写在沙盒容器里的上报文件 `Data/Documents/app_data/magicdy/report_pending.dat`（JSON）：

```
"library_name":"wechat.dylib","error_code":-700,"error_msg":"dependency closure failed","error_stage":8
```

`libwxld.dylib` 里相关的字符串还有 `relative managed path is absent from discovered inventory`、
`binding-preflight`、`dependency-closure`。模块文件缺失时弱依赖直接跳过，所以不出错。
排查时用的诊断库插进去也证实了：退出来自 `LdMain` 返回后 dyld 调用的 `exit(-1)`，不是谁主动杀进程。

### 解决

load command 改挂在**主程序** `Contents/MacOS/WeChat` 的 arm64 切片上
（`LC_LOAD_WEAK_DYLIB @executable_path/../Resources/libwxar_tip.dylib`）。主程序由 dyld 直接加载，
不经过 `libwxld` 的检查。模块的构造函数本来就只注册 `_dyld_register_func_for_add_image`，
等 `wechat.dylib` 被加载时按 `LC_UUID` 认出来再填槽，所以模块代码不用改。

`wechat.dylib` 上仍然打桩和两处跳转；模块没加载时槽是 0，桩退回原逻辑（`EXPECT_OFF=1` 的 e2e 覆盖）。
工具里补丁点可以单独写 `binary`，270627 的两条 load command / 文件头条目就写的是 `Contents/MacOS/WeChat`。

### 验证

- 用独立 bundle id（`com.tencent.xinWeChat.wxartest`，沙盒容器分开，不碰真实数据）的副本启动 30 秒不退出，
  系统日志出现 `wxar.tip: active (270627)`，加载器不再上报失败；
- `runtime/e2e.cpp` 在该副本上全部通过（内容、类型、群聊、间隔、并发），`EXPECT_OFF=1` 时退回普通提示；
- 在已装 `keeptip` 的微信上 `apply --variant keeptip-content --dry-run` 通过，可以直接升级；
- 用 `install.sh` 装到真实的 4.2.1 上，私聊撤回的提示显示了内容并排在原消息下面（日志 `revoke hit=1 changed=1`、`moved back`）。

## 后续加新版本时

1. 反汇编定位解析函数、它的唯一调用点、Message 终结器，核对 Message 字段偏移；
2. 改 `runtime/wxar_tip.cpp` 的 `kProfiles` 表（UUID + 地址 + 偏移）和 `runtime/gen_patch.py` 的 `BUILDS` 表
   （桩位、槽位、空洞上限）；
3. `./runtime/build.sh` 重新编译（会回写 `patches.json` 里的 SHA-256），
   `python3 runtime/gen_patch.py <构建号> <wechat.dylib 的 arm64 切片> entries.json [主程序的 arm64 切片]`
   生成补丁字节（切片都取自未打补丁的原版，`lc_host` 为 `main` 时要给主程序切片）；
4. `apply --dry-run` + 副本实打 + `runtime/e2e.cpp` 全绿，**还要确认微信能正常启动**。
   启动测试用换了 bundle id 并重签的副本，免得碰真实聊天数据；起不来先看容器里的
   `app_data/magicdy/report_pending.dat`，加载器会把失败原因写在里面。
