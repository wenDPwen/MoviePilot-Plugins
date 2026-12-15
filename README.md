# MoviePilot 自用插件仓库

本仓库提供 5 个 MoviePilot 插件。V3 专用版本为 `2.0.0`，要求 MoviePilot `>=3.1.0`，使用宿主的一次性任务调度接口；原 V2 版本继续保留。

## 插件

| 插件 | V2 版本 | V3 版本 | 迁移说明 |
| --- | --- | --- | --- |
| RSS资源择优下载 | 1.0.3 | 2.0.0 | 按来源、原生 ID 和季集归组，兼容原下载历史 |
| 院线电影订阅 | 1.1.7 | 2.0.0 | 使用 V3 订阅接口，保留已处理电影记录 |
| 帧影自动签到 | 1.0.3 | 2.0.0 | 保留配置、积分日历及签到记录 |
| 福利吧自动签到 | 1.0.5 | 2.0.0 | 保留配置、安全问题、福利统计和签到记录 |
| Sunny签到 | 1.0.2 | 2.0.0 | 保留配置、魔力奖励日历和签到记录 |

## MoviePilot 使用方式

在 MoviePilot 中添加第三方插件市场仓库时，填写：

```text
https://github.com/wenDPwen/MoviePilot-Plugins
```

V3 使用 `package.v3.json` 和 `plugins.v3/`；V2 继续使用 `package.v2.json` 和 `plugins.v2/`。旧索引禁用 V3 回退，避免加载不兼容的通知与媒体接口。仓库采用源码分发，无需 GitHub Release。

## 从 V2 升级及「需确认仓库」提示

添加市场仓库只是让 MoviePilot 发现插件，不等于为已安装插件绑定更新来源。跨主版本升级前先备份配置及数据库，不要先卸载、重置插件或清空历史。

1. 确认 MoviePilot 版本不低于 `3.1.0`，在插件市场刷新仓库。
2. 对显示「需确认仓库」的插件，打开「我的插件 → 插件卡片 ⋮ → 关于」，在「仓库」一栏点击「绑定」（盾牌加号）。若已列出候选仓库，直接选择即可。
3. 选择 `wenDPwen/MoviePilot-Plugins`，核对候选包是 `v3` 代际的 `2.0.0` 或更新版本，再确认绑定。绑定会立即安装该仓库的当前版本。若只能看到 `1.x` 或没有候选，请先核对 GitHub `main` 分支的 `package.v3.json` 是否已发布且可由 MoviePilot 访问。
4. 其余显示该提示的插件分别绑定。已绑定到本仓库的插件可直接检查更新。升级后核对启用状态与定时任务。

原插件 ID、配置前缀及数据键保持不变。RSS 与院线历史删除改用管理员登录态，不再向页面传递系统 API 密钥。新版写入的媒体键包含来源，不建议直接把新版数据交给旧版插件使用。

## 验证

在仓库根目录执行。V3 测试使用官方 MoviePilot `v3.3.4` 源码及其 `uv sync --frozen` 环境，单独进程运行，使用宿主测试数据库和网络隔离，不连接真实账号、媒体服务器或下载器。

```sh
export MOVIEPILOT_ROOT=/path/to/MoviePilot
"$MOVIEPILOT_ROOT/.venv/bin/python" -m pytest tests/v3 -q
"$MOVIEPILOT_ROOT/.venv/bin/python" -m unittest discover -s tests -p 'test_*.py' -q
```
