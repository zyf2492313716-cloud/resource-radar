# 资源雷达

一个本地常驻的资料检索服务，把福利库、网盘资源、arXiv、PubMed、GitHub、Hacker News 收到同一个查询接口里。命令行能用，MCP 客户端能用，支持 Skill 的 Agent 也能直接用。

默认接资源雷达的公开演示实例，只读、匿名、有频率限制，所以本地会存一份 SQLite 索引和缓存。也可以改成自己部署的实例，或者只用四个实时源。

## 能做什么

- 找免费额度、限免软件、游戏喜加一、网盘资料、好价
- 查 arXiv 和 PubMed 论文，带 DOI 或 arXiv 编号
- 搜 GitHub 仓库，按 star 排序
- 搜 Hacker News 技术热帖
- 一次查询并联多个源，统一字段、去重、按来源分组
- 把同样的能力暴露成 MCP 工具，给 Claude、Cursor、DSH 这类客户端调用

## 快速开始

要求 macOS 13 以上，系统自带 python3 即可，不需要 Docker，不需要 API key。

```bash
git clone https://github.com/zyf2492313716-cloud/resource-radar.git ~/.agents/skills/resource-radar
cd ~/.agents/skills/resource-radar
bash install.sh
```

安装脚本会做四件事：注册 LaunchAgent 开机自启、启动本地服务、等健康检查通过、生成一份 MCP 配置到 `~/.config/resource-radar/mcp.json`。

先跑一条看看：

```bash
python3 scripts/radar.py hunt "metagenomics" --limit 3
python3 scripts/radar.py papers "causal inference" --limit 3
python3 scripts/radar.py repos "markdown editor" --limit 3
python3 scripts/radar.py freebie --min-score 70
```

## 命令行

`hunt` 是多源检索，`sources` 可选 `radar,arxiv,pubmed,github,hn`，默认 `all`。

```bash
python3 scripts/radar.py hunt "肠道菌群 宏基因组" --sources radar,arxiv,pubmed --limit 5
python3 scripts/radar.py hunt "AI 绘画" --sources radar --json
```

`search`、`latest`、`freebie`、`pan`、`news`、`opensource` 查本地索引，支持这些过滤条件：

```bash
python3 scripts/radar.py search "夸克网盘" --category pan --days 30
python3 scripts/radar.py freebie --min-score 70 --unexpired --limit 10
python3 scripts/radar.py latest --limit 20 --summary
```

`show` 取单条详情，`stats` 看库概况，`taxonomy` 看分类口径，`health` 查实例连通性，`serve` 前台启动服务。

`--json` 输出原始结构，方便接管道。`--no-local` 跳过本地服务直接查远端。

## 在对话里用

这个仓库本身就是一个 Agent Skill。装到 `~/.agents/skills/resource-radar` 后，支持 Skill 的客户端会读到 `SKILL.md`，用户直接说需求即可：

- 帮我找找最近免费的 AI 额度
- 有没有讲宏基因组分析的论文
- 找个能自托管的书签工具
- 夸克网盘里有没有建筑类的资料

Agent 会按 `SKILL.md` 里的选路规则调命令，输出时保留原始链接、来源、获取方式和兑换码。

## MCP 接入

安装后生成的配置长这样，把 `mcpServers` 那段合并进客户端配置即可：

```json
{
  "mcpServers": {
    "resource-radar": {
      "command": "/usr/bin/python3",
      "args": ["/Users/you/.agents/skills/resource-radar/scripts/radar_mcp.py"]
    }
  }
}
```

暴露五个工具：

- `search_resources` 多源检索
- `get_resource` 取单条详情
- `radar_stats` 库概况
- `refresh_index` 触发增量同步
- `list_sources` 列出可用来源

协议是 stdio JSON-RPC，版本 2024-11-05，无第三方依赖。

## Docker 运行

不想在本机常驻 Python 服务，或者要放到服务器上，可以直接用 compose。镜像只跑聚合服务，CLI 和 MCP 仍然用本机 Python 调接口。

```bash
docker compose up -d --build
curl -s http://127.0.0.1:8791/health
```

默认映射到 8791。如果本机 launchd 服务已经占了这个端口，换一个：

```bash
RADAR_PORT=8792 docker compose up -d --build
```

数据放在 named volume `radar-data`，重建容器不会丢。彻底清掉用 `docker compose down -v`。镜像以非 root 用户运行，端口只映射到 127.0.0.1，不会暴露到局域网。

## 本地接口

服务只监听 `127.0.0.1:8791`，不对外暴露。

- `GET /health` 健康状态
- `GET /search?q=&sources=&limit=&kind=&category=&obtain=&days=&min_score=` 多源检索
- `GET /item?id=` 单条详情
- `GET /stats` 库概况
- `GET /sources` 来源列表
- `POST /refresh` 触发后台同步

端口、同步间隔、上游实例都在 `config.json` 里改，也可以用环境变量 `RADAR_INSTANCE` 临时覆盖实例地址。

## 数据与边界

- 默认实例是别人维护的公开演示站，只读、匿名限流。本地索引和缓存就是为了少打上游。
- 演示站的外部检索只配了 SearchGal，PanSou 和 SearXNG 没配 baseUrl。要网盘全量检索得自己部署实例。
- 本地只增量同步最近和高分两批，查到深处会实时向上游补一次。
- arXiv、PubMed、GitHub、HN 是实时接口，结果随上游排序变化，引用以链接为准。
- 网盘资源可能涉及版权，这里只做检索和引用，不批量转存，不帮绕付费墙。
- 安装脚本目前只写了 macOS 的 launchd。Linux 可以手动跑 `python3 scripts/radar_service.py`，用 systemd 托管需要自己写 unit。

## 测试

离线单元测试，不碰网络，不碰真实数据目录：

```bash
python3 -m unittest discover -s tests -v
```

在线冒烟测试，会打真实实例、真实数据源和真实 MCP 协议，需要本地服务已经起来：

```bash
python3 tests/smoke_live.py
```

## 卸载

```bash
cd ~/.agents/skills/resource-radar
bash install.sh --uninstall
```

只停服务、移除开机自启，`~/Library/Application Support/ResourceRadar` 里的数据库和日志保留。要清干净就手动删这个目录。

## 目录

```text
.
├── SKILL.md                  Agent Skill 定义与工作流
├── install.sh                安装、卸载、开机自启
├── config.json               实例地址、端口、同步间隔
├── Dockerfile                容器镜像
├── docker-compose.yml        本地或服务器编排
├── scripts/
│   ├── radar.py              命令行入口
│   ├── radar_service.py      本地聚合服务与 SQLite 索引
│   └── radar_mcp.py          MCP stdio 服务
├── tests/
│   ├── test_service.py       服务与 HTTP 接口单测
│   ├── test_cli_mcp.py       CLI 与 MCP 单测
│   └── smoke_live.py         在线冒烟
└── README.md
```

## 许可

MIT
