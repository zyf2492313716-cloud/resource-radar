---
name: resource-radar
description: 找资源和资料的多源检索台，覆盖免费福利、限免软件、网盘分享、开源项目、arXiv 论文、PubMed 文献、GitHub 仓库和技术热帖。用户要找资料、找资源、找免费额度、找网盘链接、查论文、找开源轮子、蹲羊毛或比价时使用。
---

# 资源雷达

本地常驻的聚合服务加一套命令行。索引来自资源雷达福利库、arXiv、PubMed、GitHub、Hacker News，服务装在 ~/Library/Application Support/ResourceRadar，开机自启，只监听 127.0.0.1。

## 怎么选路

- 泛找资料、跨领域调研，用 hunt
- 只要论文，用 papers
- 只要开源轮子，用 repos
- 只要免费福利、网盘、好价，用 freebie、pan、search
- 要看某条的原文或详情，用 show

## 命令

脚本在 scripts/radar.py，用 python3 调，路径按本 SKILL.md 所在目录解析。

```
python3 scripts/radar.py hunt "肠道菌群 宏基因组" --sources radar,arxiv,pubmed
python3 scripts/radar.py papers "causal inference" --limit 5
python3 scripts/radar.py repos "markdown editor" --limit 5
python3 scripts/radar.py freebie --min-score 70
python3 scripts/radar.py pan --days 30
python3 scripts/radar.py search "夸克网盘"
python3 scripts/radar.py show 170609
python3 scripts/radar.py stats
python3 scripts/radar.py external "关键词" --providers pansou
```

hunt 的 sources 取 radar、arxiv、pubmed、github、hn，all 表示全查，默认 all，每个源 limit 条。
search、freebie、pan、latest、news、opensource 支持 --kind、--category、--obtain、--tag、--min-score、--free、--codes、--sort、--since、--days、--unexpired、--limit（最多 200）、--offset。
通用开关有 --json、--no-local、--include-noise、--any。关键词只有 search 和 hunt 接。

服务没起时命令会自动把服务拉起来，不用手动开。

## 分类口径

形态 kind：freebie 白嫖、deal 好价、opensource 开源、news 重要新闻、info 行业资讯。噪音 noise 不进公开分类。

获取方式 obtain：free 直接白嫖、conditional 有条件、lottery 抽奖、trial 试用、promo 推广、paid 付费。

分类 category 共 28 个，常用的是 pan 网盘、course 网课、ai 大模型额度、software 软件授权、game 游戏喜加一、vps 主机、opensource 开源、edu 教育题库、design 素材、dev 开发工具。完整口径跑 taxonomy。

## 结果怎么处理

1. 每条都带原始链接，别只报标题
2. 必须标来源。radar 是已审核索引，arxiv、pubmed、github、hn 是实时查询，后者要标未做二次核验
3. 福利类必须标获取方式，抽奖和试用不算白嫖，推广要说明是广告
4. 兑换码和截止时间原样带出，过期了直接说失效
5. 同一条被多源报道时，取分最高或最权威的当主条目，其余当佐证
6. 论文给 DOI 或 arXiv 编号，仓库给 star 数，方便判断分量

## 拼装自己的工作流

1. 拆意图，是要免费额度、要文件、要教程、要论文，还是要新闻事实
2. hunt 打一遍，看各源分别给出什么
3. 命中太少就把关键词换成领域内的正式说法，中文换英文再跑一次 papers 或 repos
4. 需要原文就用 show 或直接抓链接
5. 输出按来源和获取方式分组，免费的放前面，抽奖和推广单独列

这套流程的价值不在抓，在筛：先按关键词和分类粗筛，再用质量分和获取方式去掉假福利，最后才给到人。雷达没有的领域，照同样的六档获取方式手工打标。

## 服务与安装

```
bash install.sh            安装或重装，含开机自启
bash install.sh --uninstall 停止并移除自启
curl -s http://127.0.0.1:8791/health
```

服务日志在 ~/Library/Application Support/ResourceRadar/logs/service.log，数据在同目录的 radar.db。端口默认 8791，改 config.json 的 local_port 后重跑安装。

安装器会顺手写一份 MCP 配置到 ~/.config/resource-radar/mcp.json，支持 MCP 的客户端可以直接引用。MCP 暴露五个工具：search_resources、get_resource、radar_stats、refresh_index、list_sources。

## 坑

- 上游演示实例只读，匿名访问有频率限制，本地索引和缓存就是为这个准备的
- 本地只增量同步最近和高分两批，查到深处会实时向上游补一次
- 外部检索里 PanSou 和 SearXNG 在演示站没配，只有 SearchGal 可用，要网盘全量得自建实例
- 网盘资源可能涉及版权，只做检索和引用，不批量转存，不帮绕付费墙
- 服务只监听回环地址，别改成 0.0.0.0
- 论文和仓库是实时接口，结果会随上游排序变化，引用时以链接为准
