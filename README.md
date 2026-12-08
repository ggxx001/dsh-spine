# 脊髓（dsh-spine）

跑在 Windows 上的 agent 操作系统层：**43 个动词，一个入口；每次动作发一张回执。**

- 回执只有三种状态：`ok: true`（动作发生，留下痕迹）/ `ok: false`（没做成，原因写清楚）/ `ok: null`（没查到底，不许当成功）。
- 不调接口，真的点、真的打字、真的拖——Win32 SendInput。
- 跑之前先量（元素在不在、窗口在前台没有），跑完留痕（回执 + 账本）。
- 三层刹车：STOP 标志 / 让位闸（人一动就让开）/ 判据（动作前后必须有可观察的变化）。

## 它不是什么

- 不是 agent 本体。它只给事实：找得到、点得动、有记录；**判断留给调用它的模型**。
- 不是「一次跑完 N 步」的黑盒。每一步都能停、都能查。

## 结构

```
index.js          DSH 插件入口（工具定义、参数校验、调用内核）
cordis.patch.yml  插进 DSH 的 patch
python/           内核：动作、元素、导航、闸、验收、反射服务
locale/           界面中文名
```

## 用法（DSH 内）

装成本地插件后，模型侧看到的就是一组 `spine_*` 工具：`act` / `see` / `find` / `keys` / `wait` / `verify` …
命令行等价物：`spine act --name 保存 --window 记事本`。

## 版本

- 本仓 = 2026-12-07（v2026-12-07.1）：多步任务执行与断点续跑。
- 早期单文件实现（2026-11-22 及以前）留在 tag `legacy-2026-11-22`。

## 许可

见 LICENSE。

---
# dsh-spine（脊髓）

用**真实鼠标键盘**操作本机任何窗口的 DSH 插件：找元素、点、打字、按键、滚动、拖拽，并回读验证是否落地。

整包自带 python 内核和数据目录，不依赖安装位置，可以直接拷给别人。

## 装

```powershell
# 1) 放进 profile 的 node_modules（或做 junction）
cmd /c mklink /J "%USERPROFILE%\.dsh\profiles\desktop\node_modules\@local\dsh-spine" "D:\嘎嘎大鱼\插件\dsh-spine"

# 2) 在 profile 的 package.json 里加依赖
#    "@local/dsh-spine": "file:../../../../嘎嘎大鱼/插件/dsh-spine"

# 3) 在 profile 的 dsh.profile.bundles 里加 "@local/dsh-spine"

# 4) 重启 DSH（新工具要重启才注册）
```

装好后多出三个工具：`spine`（主入口）、`reflex_status`、`reflex_run`。

## 用

```
spine(verb="status")                                   # 服务/版本/元素库
spine(verb="find", window="记事本", name="保存")        # 按名字找，返回句柄与坐标
spine(verb="click", window="记事本", name="保存", dry=true)   # 先干跑
spine(verb="type", text="hello", window="记事本", expect="hello")
spine(verb="key", keys="^s", window="记事本")
spine(verb="selfcheck", window="记事本")                # 开工自检，默认给摘要
```

动词全表：`status see find click hover rclick dbl drag type verify key scroll ops selfcheck elements macro msg wait icons learn observe window popups gate`。

所有真动作自动过：`STOP` 急停文件、让位闸（人在动键鼠就不动）、窗口归属锁（不点错窗口）。

## 数据目录

默认 `data/`（可用 `SPINE_DATA` 覆盖）：

```
data/
  eye-test/            钩子状态、让位闸自检
  训练/                失败证据、回执折叠
  验收/                验收结果 json
  宏/                  宏库（*.chain.json）
  spine-token.txt      可选：8811 反射服务的 token
```

元素库：`python/学习到的元素.json`（可用 `SPINE_LIB` 指向别处）。没有它也能跑，只是每次 find 落到模板层，更慢。

## 环境变量

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `SPINE_DATA` | 数据目录 | `<包>/data` |
| `SPINE_BASE` | 内核认为的「工作区根」 | `<包>/data` |
| `SPINE_STATE` | 闸门状态目录 | `<pack>/data/eye-test` |
| `SPINE_LIB` | 元素库路径 | `<包>/python/学习到的元素.json` |
| `SPINE_PY` | python 解释器 | `python`（PATH 里第一个） |

要求：Windows + Python 3.11（依赖 `Pillow`、`pywin32`、`zstandard` 等，见 `python/requirements.txt`）。

## 可选

- **OmniParser 模型**（图标识别）：默认找 `E:\models\OmniParser-v2`，没有就跳过图标层，其余动词照常。
- **CDP**（网页/Electron 壳）：目标程序自己开调试端口（如 DSH 的 9223），脊髓会去探；没有就走 UIA/模板。

## 分享

1. 删掉 `data/` 里你自己的训练证据与 token（`data/训练`、`data/验收`、`data/spine-token.txt`）。
2. 元素库 `python/学习到的元素.json` 里是**你的界面元素名**，要分享就删，让别人自己学。
3. 整个目录压 zip 即可；别人解压后按「装」的四步走。

## 边界（不是 bug，是设计）

- 不点「别人的账户」：登录/支付这类动作仍要人确认。
- 让位闸依赖 `input_watch.py` 的低级钩子；钩子死掉时自动退回时间戳近似（更保守）。
- `python/act.exe` 是动作注入辅助，删了仍能用 UIA/消息模式，但某些自绘控件点不动。

