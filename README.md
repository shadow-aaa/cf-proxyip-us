# cf-proxyip-us

[![ProxyIP Auto Update](https://github.com/LeilaoMi/cf-proxyip-us/actions/workflows/proxyip-auto-update.yml/badge.svg)](https://github.com/LeilaoMi/cf-proxyip-us/actions/workflows/proxyip-auto-update.yml)

自动维护一个**日本 + 德国 + 美国（JP+DE+US）混合出口池**的 Cloudflare ProxyIP：GitHub Actions 定时收集第三方 ProxyIP 候选、验证、测速排序，按地区各选出代表 IP，其中 **DE、US 各 1 个写入 DNS-only 域名 `sgde.181300.xyz`**，JP 仅在开关打开时额外写入；同时用 Worker + KV 在 `sgde-edge.1492862824.workers.dev` 分发备用池、单地区列表（`/jp.txt`、`/de.txt`、`/us.txt`）和完整报告。

> 本 fork 的部署目标：`PROXYIP_TARGET_COUNTRIES=JP,DE,US`，优先 colo `NRT,FRA,IAD`；主 IP 只在 DE/US 中 failover，JP 始终参与选池，由 `PROXYIP_DNS_INCLUDE_JP`（默认关闭）决定是否进 DNS。检测接口使用自建 `sgde-check` Worker（通过 GitHub Secret `CHECK_APIS` 配置）。

> 本文只写机制和默认值，不写死当前 IP、候选数量或延迟。实时数据看 `/health`、`docs/` 或 Actions 日志。

**目录**：[快速使用](#快速使用) · [接口](#接口) · [认证](#认证) · [工作原理](#工作原理) · [候选来源](#候选来源) · [候选预算](#候选预算) · [验证](#验证) · [排序](#排序与测速worker-侧为主) · [主-ip-与-failover](#主-ip-与-failover) · [自动化与部署](#自动化与部署) · [配置](#配置) · [本地运行](#本地运行) · [已知限制](#已知限制) · [排障](#排障指南) · [仓库结构](#仓库结构)

## 快速使用

在 edgetunnel / VLESS Worker 等客户端的 ProxyIP 字段填写：

```text
sgde.181300.xyz
```

| 域名 | 作用 |
|---|---|
| `sgde.181300.xyz` | **实际使用的 ProxyIP**。DNS-only（灰云）2~3 条 A 记录：DE、US 常在，JP 在开关 `PROXYIP_DNS_INCLUDE_JP` 打开时额外加入，TTL 300 |
| `sgde-edge.1492862824.workers.dev` | Worker 数据分发：首页、备用池、报告、Token。**不要**填进 ProxyIP 字段 |

> ProxyIP 只在目标网站托管在 Cloudflare 上时才会被用到；访问非 CF 站点时流量直接从你的 Worker 出口发出，与本项目无关。

## 接口

`/`、`/health`、`/robots.txt` 公开；下表其余接口需要[认证](#认证)；未列出的路径直接返回首页。

| 路径 | 内容 |
|---|---|
| `/` | 状态页，同时签发访问 Cookie |
| `/health` | 公开的最小健康信息：`ok`、`stale`、`age_minutes`、`count`、`checked_at` |
| `/health/full` | 详细健康信息 |
| `/current.txt` | 当前主 IP（DE/US，始终是 DNS A 记录之一） |
| `/current.json` | 主 IP 详情 + failover 状态 |
| `/standby.txt` | 备用池，最多 10 个，同一 ASN 最多 2 个 |
| `/top5.txt` | 主 IP + 前 4 个备用，同一 ASN 最多 1 个 |
| `/best.txt` | 排名前 20 |
| `/all.txt` | 全部通过检测的 JP/DE/US 候选（按排序） |
| `/jp.txt`、`/de.txt`、`/us.txt` | 仅 JP / 仅 DE / 仅 US 的通过检测候选 |
| `/v2ray.txt`、`/base64.txt` | `all.txt` 的 Base64 编码，**不是**节点订阅 |
| `/full.json` | 完整报告（来源统计、每个 IP 的质量与测速；不含检测接口地址，发布前已剥掉记录里的 `checker` 字段） |
| `/state.json`、`/history.json` | failover 状态、主 IP 切换历史 |
| `/stats` | ASN / colo / 延迟分布 |
| `/token` | 当天的 HMAC Token（需签名 Cookie 或有效 HMAC Token） |

数据新鲜度：`/health` 在数据超过 6 小时时 `stale=true`，超过 12 小时 `ok=false`（HTTP 状态码仍是 200）。

## 认证

两种方式，任一通过即可：

1. **签名 Cookie**：浏览器访问首页后获得 `proxyip_access=<过期时间>.<HMAC>`，有效期 8 小时。Worker 精确解析 Cookie 名并校验签名和过期时间，手写的 Cookie 无效。
2. **HMAC Token**：`YYYYMMDD-<HMAC-SHA256(secret, YYYYMMDD) hex>`，按 UTC 日期生成；当天和前一天的 Token 都有效（UTC 零点有 24 小时宽限期），使用常量时间比较。

```bash
curl -c c.txt -A Mozilla/5.0 https://sgde-edge.1492862824.workers.dev/                     # 拿 Cookie
curl -b c.txt -A Mozilla/5.0 https://sgde-edge.1492862824.workers.dev/token                # 拿 Token
curl -H "Authorization: Bearer <TOKEN>" https://sgde-edge.1492862824.workers.dev/all.txt   # 程序化访问
```

- 常见 bot、curl、wget、python-requests 等 UA 在没有合法 Token 时直接 403（Cookie 也不行），所以脚本请用 Bearer Token。UA 由客户端自报，改 UA 就能绕过，这一条只挡默认配置的爬虫。
- Token 也可以用 `?t=<TOKEN>` 传，但不推荐。
- Worker Secret `PROXYIP_SECRET` 未配置时不签发 Cookie，只能使用 `ALLOW_LEGACY_DATE_TOKEN=1` 的旧日期 Token（默认关闭）。

> **这只是防爬，不是保密。** 任何人打开首页都能拿到 Cookie，而且同样的数据就在本公开仓库的 `docs/` 里。需要真正的访问控制，请用 Cloudflare Access 或把仓库设为私有。

## 工作原理

```text
GitHub Actions（cron `*/30 * * * *` UTC，也可手动触发；JP 的 DNS 开关见 `PROXYIP_DNS_INCLUDE_JP`）
 │
 ├─ build_dataset.py
 │   ├─ ① 收集      文本源 + 域名源 + allowlist + 当前 DNS IP，剔除 Cloudflare 官方段和 denylist
 │   ├─ ② 预算      按优先级取前 PROXYIP_MAX_CANDIDATES（默认 2000）
 │   ├─ ③ 验证      cmliu 检测接口（CHECK_APIS 依次故障转移）：落地族由国家/ASN/colo/bot score 所在出口判定
 │   │              PROXYIP_IPV6_ENABLED 默认关闭（要求 supports_ipv4）；打开时要求 supports_ipv6（IPv6 落地）
 │   │              接口自身故障的 IP 退避后低并发重测一轮；无有效 IP 且接口故障 ≥90% 时直接退出、不发布
 │   ├─ ③b 1034 限制 所有目标地区候选（JP/DE/US）经 edgetunnel Worker 做端到端访问；返回 1034、超时、握手失败等直接排除
 │   ├─ ④ 测速排序  sgde-check Worker 侧延迟 → 7 天稳定性 → 前 30 个 CI 下载 10MB 测吞吐（本机阶段 4 默认关闭）
 │   ├─ ⑤ 过滤      只留目标国家（本 fork JP/DE/US），同一 ASN 最多 10 个（主 IP 永远保留）
 │   ├─ ⑥ 选主      主 IP 只在 DE/US 中选且健康就保留；主 IP 被 1034 限制排除时立即 failover，其他连续失败才 failover
 │   └─ ⑦ 输出      docs/*.txt / *.json、ip_history.json
 ├─ validate_outputs.py + unittest
 └─ scripts/auto_update.py
     ├─ wrangler deploy   每次运行都会部署（不管 worker.js 有没有改动）；放在最前，失败时线上数据不动
     ├─ sync_kv.py        Cloudflare REST API bulk 一次写 15 个 KV key，瞬时错误退避重试
     ├─ sync_dns.py       Cloudflare REST API 同步 DE/US（+可选 JP）多条 A 记录
     ├─ git commit/push docs/ 数据快照（线上一变就先提交，失败重试 3 次）
     └─ 线上验证 + audit.py

Cloudflare：Worker sgde-edge（只读 KV 分发，不做扫描）· KV SGDE_EDGE_KV（绑定 PROXYIP_KV）· DNS-only A 记录 sgde.181300.xyz（DE/US，JP 可选）
```

## 候选来源

只收第三方中转 ProxyIP 入口，当前入口地址来自 IPv4 源（文本源/域名 A 记录），下载 `https://www.cloudflare.com/ips-v4` 后剔除 Cloudflare 自身的 IP 段。`PROXYIP_IPV6_ENABLED` 管的是**落地地址族**，不是入口地址族。

| 来源 | 类型 | 说明 |
|---|---|---|
| `zip.cm.edu.kg/all.txt` | 文本 | 只取标记 `#JP`、`#DE`、`#US`、端口 443 的行，候选主力 |
| `ipdb.api.030101.xyz/?type=proxy` | 文本 | 纯 IPv4 列表，无地区标记、默认端口 443；全部进入候选，由检测接口判定地区 |
| `ProxyIP.{US,JP,DE}.CMLiussss.net` | 域名 A 记录 | 带 US / JP / DE 地区提示 |
| `ProxyIP.{HK,KR,SE,NL,FI,GB}.CMLiussss.net` | 域名 | 地区不在 `PROXYIP_TARGET_COUNTRIES` 内时**直接跳过**，不占检测预算 |
| `us-proxyip.bestcf.eu.cc`、`de-proxyip.bestcf.eu.cc`、`jp-proxyip.bestcf.eu.cc` | 域名 A 记录 | 从主机名前缀得到 US / DE / JP 地区提示；每个域名可能返回多条 A 记录 |
| `sjc.o00o.ooo`、`pyip.ygkkk.dpdns.org`、`bpb.yousef.isegaro.com`、`ip.111000.de5.net` | 域名 A 记录 | 没有地区提示；当前 `pyip.ygkkk.dpdns.org` 解析到 Cloudflare 官方 IP，会被过滤 |
| `cdn.xn--b6gac.eu.org`、`cdn-all.xn--b6gac.eu.org` | 域名 | 没有地区信息 |
| `edgetunnel.anycast.eu.org`、`ts.hpc.tw`、`bestproxy.onecf.eu.org` | 域名 | 保留在配置里，但近期没有 A 记录，`full.json` 的来源统计会记 `no A record` |
| `allowlist.txt` / `denylist.txt` | 手动 | 临时加入 / 排除，格式 `1.2.3.4`、`1.2.3.4:443`、`1.2.3.4:443#JP` |
| 当前 DNS 主 IP | 自动 | 永远加入候选，保证主 IP 每轮都被检测 |

每个来源的条数、接受数和错误都记录在 `full.json` 的 `summary.sources`。

## 候选预算

候选总数通常超过 `PROXYIP_MAX_CANDIDATES`（默认 2000），超出部分按以下优先级截断：

1. 当前主 IP
2. 近 8 次检测内成功过的 IP（来自 `docs/ip_history.json`）
3. 带目标地区提示的 IP（`#JP` / `#DE` / `#US` 或 `ProxyIP.JP.*` / `ProxyIP.DE.*` / `ProxyIP.US.*` / `us-proxyip.*` / `de-proxyip.*` / `jp-proxyip.*`）
4. 其余按 `sha256(UTC日期|IP)` 排序：每天换一批，几天内能把整个池子轮一遍

> 2026-10 之前是按 IP 字符串排序后截断，每轮都会固定丢掉 `216.x` 之后约 30% 的地址段。

## 验证

- 检测接口来自上游 [cmliu/CF-Workers-CheckProxyIP](https://github.com/cmliu/CF-Workers-CheckProxyIP)。默认 `CHECK_APIS` 依次是：
  1. `https://check.proxyip.cmliussss.net/check`：目前唯一实测可用的主接口。
  2. `https://api.check.proxyip.cmliussss.net/check`：上游 2026-10-21 加 `API_HOST` 后官方页面改调的 API 域名，但截至 2026-11-07 它跑在 Cloudflare Snippets 上，探测全部返回 `connect() is not available in Snippets`。保留作备用，上游修好后自动生效。
  - `api.090227.xyz` 已于 2026-11-06 改为 Snippets，同样不可用，已移除。
- 每个候选调用 `<CHECK_API>?proxyip=<ip>`（并发 24，单次超时 35 秒，每个接口最多试 2 次），默认读取 `probe_results.ipv4.exit`；`PROXYIP_IPV6_ENABLED=1` 时读取 `probe_results.ipv6.exit`，并以此为风险、地区、ASN、colo 和 Cloudflare bot management 字段。
- **接口故障转移**：网络 / HTTP 错误，或返回 `connect() is not available` 这类接口自身故障时，换下一个接口；候选本身不通（如 connection refused）不换。
- **1034 端到端限制（所有目标地区）**：通过 cmliu 检测的 **目标地区候选（JP/DE/US）**都要经 edgetunnel Worker（CI 使用 `unban.181300.xyz`）走一次真实 VLESS + WebSocket 访问目标站点（默认 `urlimage.cc`）；返回 `error code: 1034`、超时、握手失败等非正常响应的候选直接排除出候选池和所有输出。主 IP 被排除会立即触发 failover（不等连续失败阈值）；若所有被测目标候选都被排除，流程直接中止，线上数据保持不变。
- **退避重试**：第一轮仍是接口故障的 IP，等 `CHECKER_RETRY_DELAY_S`（30 秒）后用 `CHECKER_RETRY_WORKERS`（6）并发再测一轮。重试轮总时长不超过 `CHECKER_RETRY_BUDGET_S`（300 秒），且必须在脚本启动后 `CHECKER_RETRY_CUTOFF_S`（1200 秒）内结束；每次请求、响应体读取和直连探测都受这个截止时间约束，没测完的 IP 保留第一轮结果。
- **错误样本**：接口故障按「接口: 错误」分组打印前 5 条。样本只记录每个 IP 最终停下的那个接口，前面接口的错误会被覆盖（含 HTTP 状态码和响应体前 200 字节，重试轮不读响应体），直接在 Actions 日志里定位。
- **故障保护**：没有任何有效 IP 且 ≥90% 结果是接口故障时，脚本以 `all ProxyIP checkers look broken` 退出，不发布空列表，线上数据保持不变。
- 落地地址族由 `PROXYIP_IPV6_ENABLED` 控制：**关闭（默认）** 只接受 `success=true` 且 `supports_ipv4=true`；**打开** 只接受 `success=true` 且 `supports_ipv6=true`（IPv6 落地）。入口地址族不参与这个开关，现有 IPv4 入口候选即可用于 IPv6 落地；`ipv6_only` 候选在开关打开时才进入池子。
- IPv6 模式的 cmliu 结果没有 `direct_https` 兜底：直连 HTTPS 只能证明 IPv4，不能证明 IPv6 落地；接口故障时这类候选不会被当作有效候选。
- 接口依次尝试，遇到第一个**不是接口故障**的结果就停；用这个最终结果判断：`success=false` 且错误文本含 `timeout` 或 `urlopen` 时，退回直连 HTTPS 探测（`direct_https`）。响应体读取阶段的连接重置等不含这两个词的错误不会回退。这类结果标记 `fallback_unverified`、加 200000 排序惩罚、不能成为健康主 IP，在 7 天成功率里按**失败**计（所以接口长时间故障会拉低历史成功率）。

## 排序与测速：Worker 侧为主

排序先过质量门槛，再按有效延迟升序。门槛内 bot score 不再加分，只在速度完全相同时做并列参考。主延迟来自 `sgde-check` 的 Worker 侧探测（`connect_ms + tls_ms + http_ms`）；CI RTT、历史稳定性和吞吐提供抖动、样本、稳定性和容量约束；本机阶段 4 默认关闭：

| 输入 | 提供什么 | 覆盖范围 | 代价 |
|---|---|---|---|
| Worker 侧检查 | `connect_ms + tls_ms + http_ms` 之和，作为主延迟 | 全部通过验证的候选 | 已包含在 cmliu 检测调用里 |
| 1 CI 本地 RTT 与抖动 | CI runner 的 TCP/TLS P50 和 max-min | 全部通过验证的候选 | 低，只握手不传数据 |
| 2 7 天成功率与历史平均延迟 | 滚动稳定性 | 已被巡检过的 IP | 免费，读 `docs/ip_history.json` |
| 3 真实下载吞吐 | CI runner 直连 ProxyIP 的 MB/s | 按当前排序取 Top N + 当前主 IP | 高，每个 IP 下载 10MB |
| 4 本机端到端（默认关闭） | 可选人工诊断 | 显式开启且文件匹配 | 由本机承担 |

### 阶段 1：CI 本地 RTT 与抖动

CI runner 对每个通过验证的候选做 `PROXYIP_PROBE_SAMPLES` 次 TCP + TLS 握手采样，保留 `rtt_p50_ms` 和 `rtt_jitter_ms`；抖动、采样数和历史稳定性用它们。Worker 侧 timing 缺失时才用这个 P50 作为 `latency_ms` 兜底；第三方检测 API 的往返时间单独保留在 `api_latency_ms`。

### 质量门槛

以下任一不满足就排到后面：

- bot score 低于 `PROXYIP_CURRENT_MIN_BOT_SCORE`，或命中 corporateProxy / verifiedBot
- `direct_https` 兜底路径（未验证出口，bot score 是硬编码值）
- 延迟高于 `PROXYIP_CURRENT_MAX_LATENCY_MS`（有 Worker 侧数据时按 `connect+tls+http`，否则按 P50）
- 抖动高于 `PROXYIP_MAX_JITTER_MS`
- 有效样本不足 `PROXYIP_PROBE_MIN_SAMPLES` 次 —— 3 次握手失败 2 次时只剩 1 个样本，抖动会被算成 0，不单独判负的话测量失败反而会伪装成最稳定
- 出口不在 `PROXYIP_TARGET_COUNTRIES`
- 7 天成功率低于 `PROXYIP_MIN_SUCCESS_RATE_7D`

### 阶段 2：滚动稳定性历史

有效成功率来自 `docs/ip_history.json` 的滚动窗口。历史不足 `PROXYIP_MIN_HISTORY_CHECKS` 次时按 `PROXYIP_HISTORY_UNKNOWN_RATE` 收缩，新候选既不会白捡满分，也不会因为没历史被质量门槛直接判负。

`docs/ip_history.json` 只保留 `PROXYIP_HISTORY_WINDOW` 次结果和 `PROXYIP_HISTORY_RETENTION_DAYS` 天内出现过的 IP，记录的是「验证通过且 CI 握手成功」，不受地区过滤和 ASN 截断影响。CI 必须把它一起提交，否则历史无法跨运行累积。吞吐另存 `mbps` / `mbps_at`，超过 `PROXYIP_THROUGHPUT_MAX_AGE_HOURS` 就不再作为历史兜底。

### 阶段 3：两级筛选与真实吞吐

候选池全部下载测速太贵，所以先按当前有效延迟（Worker 侧延迟为主）筛出 Top `PROXYIP_THROUGHPUT_TOP_N`（外加当前主 IP，它无论排多少都必须测），再对这个小池子经 ProxyIP 真实下载 `speed.cloudflare.com/__down`，记录 MB/s。单看 RTT 会选出「握手快但传输慢」的 IP，所以吞吐折算成传输耗时直接进有效延迟；没测到速的按 `PROXYIP_THROUGHPUT_UNKNOWN_MS` 计，排在所有测过速的后面。实测差异通常在 0.002–3.8 MB/s 之间，吞吐因此是排序的主导项。

当前主 IP 还额外受 `PROXYIP_THROUGHPUT_MIN_MBPS` 约束：测到的吞吐低于它，连续 `PROXYIP_FAILOVER_THRESHOLD` 次就 failover。

### 有效延迟公式

排序以 `sgde-check`（cmliu CF-Workers-CheckProxyIP 的 Worker 侧检查）返回的 Worker 侧延迟为主：

```
Worker 侧延迟 = probe_results.<landing_family>.connect_ms + tls_ms + http_ms
```

它测的是 `sgde-check Worker → ProxyIP → 目标`，不包含本机 → Worker 的 edtIP 入口，所以 edtIP 变化不会改变这个值。过门槛的按有效延迟升序排：

```
有效延迟 = Worker 侧延迟
         + PROXYIP_JITTER_WEIGHT × 抖动
         + (1 - 有效成功率) × PROXYIP_STABILITY_PENALTY_MS
         + 采样缺口 × PROXYIP_PROBE_SAMPLE_DEFICIT_PENALTY_MS
         + PROXYIP_THROUGHPUT_WEIGHT × 传 PROXYIP_THROUGHPUT_BYTES 的耗时
```

没有 Worker 侧 timing 的候选（例如直连 HTTPS 兜底）回退到原来的 `0.5 × 本次 P50 + 0.5 × 历史平均延迟`。CI runner 的 TCP+TLS P50 仍用于抖动、采样数和历史稳定性；CI 吞吐仍由固定 GitHub runner 测，不受本机 edtIP 影响。

### 阶段 4（默认关闭）：本机端到端探测

`PROXYIP_LOCAL_PROBE_ENABLED` 现在默认关闭，CI 里也显式设为 `0`。原因是本机阶段四测的是 `本机 → 当前 edtIP → Worker → ProxyIP → 目标`，包含会变化的客户端入口和单个 Worker colo，不能作为 Worker 侧 ProxyIP 排序依据；它只保留作人工诊断。`docs/probe_local.json` 即使存在也会被忽略，直到显式打开开关。

- 只有显式 `PROXYIP_LOCAL_PROBE_ENABLED=1` 时，阶段 4 才会按 `PROXYIP_LOCAL_PROBE_WEIGHT` 合并 RTT、抖动取两边更差者，并读取本地吞吐。
- 本地生成文件仍用 `PROXYIP_PROBE_ONLY=1`：`PROXYIP_PROBE_ONLY=1` 会写 `docs/probe_local.json`（`method=worker_e2e`），CI 的 `git add` 白名单没有它，不会覆盖。
- 旧文件超过 `PROXYIP_LOCAL_PROBE_MAX_AGE_HOURS` 会整份丢弃；没有 `method=worker_e2e` 的旧直连文件、`target` 或下载目标/路径不一致、IPv6 开关不一致的文件都会被忽略。
- 本地 E2E 需要 `EDT_HOST` 和有效的 `EDT_UUID`（只通过本地配置或参数，不要写进仓库）。阶段 4 吞吐默认使用 Cloudflare CDN 上的 `cdnjs.cloudflare.com/ajax/libs/onnxruntime-web/1.20.1/ort-wasm-simd-threaded.wasm`（10 MiB 预算）；`speed.cloudflare.com/__down` 经 Worker 仍会超时，不要用它做阶段 4 E2E 测速。
- 已提供 Windows 自动脚本 `scripts/local_stage4.ps1`（人工诊断/可选）：自动拉取 main、探测、检查输出，并在成功后提交并推送 `docs/probe_local.json`；`-NoPush` 只生成本地文件。不会影响当前 Worker 侧排序。
- 脚本支持 `-Socks5 <host:port>`（或 `PROXYIP_LOCAL_SOCKS5`）经 Clash 的混合端口/SOCKS5 出站；不传则直连 Worker。目标、IPv6 开关默认跟随当前 `docs/full.json`，`-Ipv6` / `-Ipv4` 可覆盖。

```powershell
# 在仓库根目录执行；缺少的 EDT_UUID 会提示输入，EDT_HOST 默认 unban.181300.xyz
powershell -ExecutionPolicy Bypass -File .\scripts\local_stage4.ps1
# 经 Clash: mixed-port 7890 时
powershell -ExecutionPolicy Bypass -File .\scripts\local_stage4.ps1 -Socks5 127.0.0.1:7890
# 只生成文件，不提交也不推送
powershell -ExecutionPolicy Bypass -File .\scripts\local_stage4.ps1 -NoPush
```

```bash
# 手工等价命令（不经过自动脚本时）
export PROXYIP_PROBE_ONLY=1
export EDT_HOST="<edgetunnel Worker 域名>"
export EDT_UUID="<edgetunnel UUID>"
python3 build_dataset.py          # 只写 docs/probe_local.json，不碰 state / history / ip_history
```

### Clash 怎么设置

阶段 4 脚本只主动连接一个地址：**edgetunnel Worker 的域名**（`EDT_HOST`）；目标站点是 Worker 内部经 ProxyIP 访问的，不需要给目标站点配 Clash 规则。

- **方式 A：Clash TUN 模式（最简单）**  
  开启 Clash/Mihomo 的 TUN 模式（Windows 还要开 Service Mode）。脚本不需要加 `-Socks5`，原始 socket 会被 TUN 接管。规则里让 `DOMAIN-SUFFIX,workers.dev` 和 `DOMAIN,<EDT_HOST>` 走 `DIRECT`（能直连 Worker）或你的代理组（不能直连时）。
- **方式 B：Clash 混合端口/SOCKS5（推荐给只开系统代理的情况）**  
  在 Clash 配置启用 `mixed-port: 7890`（支持 SOCKS5，无认证），规则里让 Worker 域名走 `DIRECT` 或代理组，然后运行：

  ```yaml
  mixed-port: 7890
  mode: rule
  rules:
    - DOMAIN-SUFFIX,workers.dev,DIRECT   # 不能直连就改成你的代理组
    - DOMAIN,<EDT_HOST>,DIRECT           # 不能直连就改成你的代理组
    - MATCH,DIRECT
  ```

  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\local_stage4.ps1 -Socks5 127.0.0.1:7890
  ```

- 只开 Clash 的**系统代理**而不开 TUN 不行：`build_dataset.py` 用原始 TCP/TLS socket，不读取 Windows 系统代理或 `HTTPS_PROXY`；必须走 TUN 或上面的 `-Socks5`。
- 脚本走 Clash 时，实际测到的是 `本机 → Clash 出口 → Worker → ProxyIP → 目标`，和没有 Clash 的直连结果会有差异；想测纯直连就关掉 TUN/不传 `-Socks5`。
- 这里说的是**阶段 4 脚本的连接路径**，不是把 `sgde.181300.xyz` 当 Clash 节点：`sgde.181300.xyz` 是 Worker 的 ProxyIP 域名，Clash 的 edgetunnel VLESS/WS 节点应指向 Worker 的 `EDT_HOST`，两者不要混用。

## 主 IP 与 failover

目标是稳定，不是追求最快。

| 情况 | 行为 |
|---|---|
| 主 IP 通过验证且满足主 IP 门槛（bot score ≥ 80、延迟 ≤ 2500 ms、吞吐 ≥ 1 MB/s、仍在 DE/US、稳定性达标、不是 fallback） | 保留，`status=healthy`，`failure_count` 清零 |
| 主 IP 质量不达标，但距上次切换不到 6 小时 | 保留，`status=degraded_quality_cooldown` |
| 主 IP 质量不达标、已过冷却，且有候选过质量门槛 | 立即切换，`history.json` 记 `reason=quality_below_threshold`，不计失败次数 |
| 主 IP 质量不达标、已过冷却，但没有候选过质量门槛 | 保留，`status=degraded_quality_no_better` |
| 主 IP 没通过验证 | 保留，`status=degraded`，`failure_count+1`；沿用上一轮的国家/ASN 并标记 `risk.stale=true`，审计放行，这样计数才会被提交 |
| 连续失败达到 `PROXYIP_FAILOVER_THRESHOLD`（默认 2） | 切到排名第一的候选，写入 `history.json` |

- **不会主动升级**：主 IP 只要过主 IP 门槛，即使排名已经掉到中游、前面有快得多的候选，也不会切换。
- 按实际调度间隔，一个失效的主 IP 通常要等两轮才会被换掉。客户端可以用 `/standby.txt` 自己做兜底。
- DNS 发布 **DE、US 各 1 条 A 记录**；JP 仍会每轮选出并保存在 `state.selected_by_country`、`jp.txt` 中，但只有 `PROXYIP_DNS_INCLUDE_JP` 打开时才写入 DNS。备用池仍只通过 Worker 分发。

## 自动化与部署

`.github/workflows/proxyip-auto-update.yml`，job 超时 45 分钟，`concurrency` 不并发。

- **设计**：每 30 分钟一次（GitHub UI 里的 `*/30 * * * *` UTC）；可用仓库变量 `PROXYIP_DNS_INCLUDE_JP` 切换 JP 是否进 DNS，或手动运行 workflow 时用 `include_jp` 输入临时覆盖。
- **实际**：GitHub 的定时任务经常延迟或被跳过，实测平均约 6–7 小时一轮，最长超过 10 小时。急用时去 Actions 页面手动 *Run workflow*。
- 合并到 `main` **不会**触发运行（没有 push 触发器），新代码在下一次运行时生效。
- 每次运行顺序：语法检查 → `build_dataset.py` → 校验 + 单元测试 → `auto_update.py`（`wrangler deploy` → 同步 KV → 同步 DNS → 按白名单提交并推送 `docs/`（失败重试 3 次）→ 线上验证 → `audit.py`）。
- 环境：Node 24、Python 3.12（workflow 里用 setup-node / setup-python 固定）；wrangler 按 `package-lock.json` 用 `npm ci` 安装，要求 Node ≥ 22.12（`package.json` 的 `engines`）。
- `wrangler deploy` 在写 KV / DNS 之前，Node 或 wrangler 出问题时线上数据保持不变。KV / DNS 同步各自记录失败、不互相连坐：任一同步失败，另一个照常执行，`docs/` 快照照常提交推送，最后以非零退出码报降级（跳过线上验证和审计，避免拿旧数据误导排障），下一轮全量重同步自愈。KV / DNS 双双失败且双双确认没写上线上（同步脚本退出码 3）时不提交快照，未确认的切换不推进 state；任一路可能已部分写入时照常提交，下一轮全量重同步对账。KV 同步走 bulk 接口一次写全部 15 个 key；502 等瞬时错误退避重试 3 次，响应报 `unsuccessful_keys` 时只重试失败的 key；429 且错误码 10048 是当日免费额度用满（00:00 UTC 重置），不重试。
- **PR 检查**（`.github/workflows/ci.yml`，PR 和 main）：语法检查、单元测试、`npm ci`、`wrangler deploy --dry-run`，不需要 secret。Dependabot 升级 wrangler 或 Actions 的 PR 也会经过它；`security.yml` 另跑 gitleaks、semgrep、zizmor、dependency-review、ruff、basedpyright。
- 一轮通常 5–10 分钟，测速约经第三方代理下载 300MB。

### JP 是否写入 DNS 的开关

- DE、US 始终各写入 1 条 A 记录；JP 每轮仍会选出，保存在 `docs/jp.txt`、`docs/state.json` 的 `selected_by_country.JP` 和 KV 的 `jp_txt` 中，只有开关打开时才额外写入 DNS。
- 默认关闭：`PROXYIP_DNS_INCLUDE_JP` 未设置或为 `false` 时，`sgde.181300.xyz` 通常解析为 2 个 IP（DE、US）；打开后解析为 3 个 IP（DE、US、JP，前提是当轮有有效 JP 候选）。
- 切换方式：GitHub 仓库 `Settings → Secrets and variables → Actions → Variables` 新增/修改变量 `PROXYIP_DNS_INCLUDE_JP` 为 `true` 或 `false`，下一轮生效；也可在 Actions 页面手动运行 `ProxyIP Auto Update` 时填 `include_jp` 输入临时覆盖（优先级：手动输入 > 仓库变量 > false）。
- 每次同步会按开关结果对齐 Cloudflare 里的全部 A 记录：打开时创建 JP 记录，关闭时删除已有 JP 记录；当前主 IP 始终是 DE/US 之一，并始终包含在 DNS 里。

## 配置

| 项 | 值 / 位置 |
|---|---|
| Worker 名 | `sgde-edge`（`wrangler.toml`，`workers_dev=true`） |
| 数据分发域名 | `sgde-edge.1492862824.workers.dev`（无自定义域） |
| KV binding | `PROXYIP_KV`（namespace id 在 `wrangler.toml`） |
| Zone / 记录 | `PROXYIP_ZONE_NAME=181300.xyz`、`PROXYIP_RECORD_NAME=sgde.181300.xyz` |
| E2E edgetunnel Worker | `unban.181300.xyz`（`proxyip-auto-update.yml` 的 `EDT_HOST_VALUE`） |

**GitHub Secrets**

| Secret | 用途 |
|---|---|
| `CLOUDFLARE_API_TOKEN` | KV / DNS REST API + `wrangler deploy`。需要的权限：Workers Scripts 编辑、Workers KV 编辑、Zone DNS 编辑 |
| `PROXYIP_HMAC_SECRET` | CI 生成 Token 做线上验证 |
| `EDT_UUID` | `unban.181300.xyz` 这个 edgetunnel Worker 的 VLESS UUID；仅作为 Secret 注入生成步骤 |

**Worker Secret**

| Secret | 用途 |
|---|---|
| `PROXYIP_SECRET` | 签发 / 校验 Cookie 和 Token。**值必须与 `PROXYIP_HMAC_SECRET` 相同**（两边名字不同是历史原因） |

`CLOUDFLARE_ACCOUNT_ID` 作为普通环境变量写在 workflow 里，它不是密钥。

**KV key**（`docs/kv-manifest.json`）：`result_json`、`current_json`、`current_txt`、`standby_txt`、`top5_txt`、`all_txt`、`jp_txt`、`de_txt`、`us_txt`、`best_txt`、`base64_txt`、`v2ray_txt`、`history_json`、`ip_history_json`、`state_json`。Worker 实际只读前面的文本 key 和 `result_json`，后 3 个是备份。

## 环境变量

门槛、排序权重、failover、同步与本机探测都可以通过环境变量覆盖。GitHub Actions 里设置的值见 `scripts/auto_update.py` 和 `.github/workflows/proxyip-auto-update.yml`；未设置时用下表默认值。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PROXYIP_TARGET_COUNTRIES` | `US` | 目标出口国家，可用逗号分隔 |
| `PROXYIP_PREFERRED_COLOS` | `IAD` | 同等风险下优先的 Cloudflare colo |
| `PROXYIP_RECORD_NAME` | `proxyip.leilaomi.cc.cd` | DNS-only A 记录名 |
| `PROXYIP_DNS_INCLUDE_JP` | `false`（关闭） | 设为 `true`/`1` 时把 JP 也写入 DNS A 记录；关闭时 JP 仍会选出并保留在 `jp.txt`、`state.selected_by_country`，但不进 DNS。GitHub 部署时用同名仓库变量，手动触发时可用 `include_jp` 输入覆盖 |
| `PROXYIP_MAX_WORKERS` | `24` | 候选验证并发数 |
| `PROXYIP_CHECK_TIMEOUT` | `35` | 单个候选检测超时，单位秒 |
| `CHECK_APIS` | `https://check.proxyip.cmliussss.net/check,https://api.check.proxyip.cmliussss.net/check` | 检测接口列表，逗号分隔，按顺序故障转移 |
| `EDT_HOST` | 空（未启用） | edgetunnel Worker 域名；与 `EDT_UUID` 同时设置才启用目标地区候选的 1034 端到端限制 |
| `EDT_UUID` | 空（未启用） | edgetunnel Worker 的 VLESS UUID，必须只通过 Secret 注入 |
| `EDT_TARGET` | `urlimage.cc` | 目标地区候选 1034 检查访问的目标站点 |
| `EDT_WORKERS` | `8` | 目标地区候选 1034 检查并发数 |
| `EDT_TIMEOUT` | `12` | 单条 1034 检查超时，单位秒 |
| `PROXYIP_E2E_REQUIRED` | `0` | 置 `1` 时若 `EDT_HOST` / `EDT_UUID` 缺失或 UUID 格式错误则直接中止，拒绝发布未经过目标地区 1034 过滤的列表（CI 使用） |
| `CHECKER_RETRY_DELAY_S` | `30` | 第一轮接口故障后，重试前的退避秒数 |
| `CHECKER_RETRY_WORKERS` | `6` | 重试轮并发数 |
| `CHECKER_RETRY_BUDGET_S` | `300` | 重试轮总预算，单位秒；实际取它与截止时间剩余秒数的较小值，不足 30 秒则跳过整轮重试 |
| `CHECKER_RETRY_CUTOFF_S` | `1200` | 重试必须在脚本启动后多少秒内结束，给后续测速和部署留时间 |
| `PROXYIP_MAX_CANDIDATES` | `2000` | 最多检测多少个候选 |
| `PROXYIP_LIST_DOMAIN` | `https://list.leilaomi.cc.cd` | `scripts/auto_update.py` 读取线上列表的地址 |
| `PROXYIP_SKIP_GENERATE` | `0` | 置 `1` 时跳过 `build_dataset.py`，直接同步已生成的 `docs/`（CI 用） |
| `PROXYIP_FAILOVER_THRESHOLD` | `2` | 当前主 IP 连续几次不过线就 failover |
| `PROXYIP_CURRENT_MIN_BOT_SCORE` | `80` | 当前主 IP 最低 bot score 门槛 |
| `PROXYIP_CURRENT_MAX_LATENCY_MS` | `2500` | 当前主 IP 最大延迟门槛 |
| `PROXYIP_SWITCH_COOLDOWN_HOURS` | `6` | 切换冷却时间，单位小时 |
| `PROXYIP_PROBE_SAMPLES` | `3` | 每个候选的本地握手采样次数 |
| `PROXYIP_PROBE_TIMEOUT` | `5` | 单次握手超时，单位秒 |
| `PROXYIP_PROBE_MIN_SAMPLES` | `2` | 过门槛要求的最少有效样本数 |
| `PROXYIP_PROBE_SAMPLE_DEFICIT_PENALTY_MS` | `2000` | 每缺 1 个有效样本折算的惩罚毫秒 |
| `PROXYIP_MAX_JITTER_MS` | `500` | 过门槛允许的最大抖动 |
| `PROXYIP_JITTER_WEIGHT` | `2` | 抖动在有效延迟里的权重，单位毫秒 |
| `PROXYIP_STABILITY_PENALTY_MS` | `4000` | 有效成功率从 100% 降到 0% 时最多加多少毫秒 |
| `PROXYIP_MIN_SUCCESS_RATE_7D` | `0.9` | 过门槛允许的最低 7 天成功率 |
| `PROXYIP_MIN_HISTORY_CHECKS` | `6` | 成功率视为可信所需的最少历史次数 |
| `PROXYIP_HISTORY_UNKNOWN_RATE` | `0.85` | 历史不足时的收缩成功率 |
| `PROXYIP_HISTORY_LAT_WINDOW` | `8` | 历史平均延迟取最近多少次的均值 |
| `PROXYIP_HISTORY_WINDOW` | `56` | 每个 IP 保留的结果次数 |
| `PROXYIP_HISTORY_RETENTION_DAYS` | `7` | 未被巡检到多少天后清理该 IP |
| `PROXYIP_THROUGHPUT_TOP_N` | `30` | 廉价 RTT 筛出多少个候选做真实下载测速 |
| `PROXYIP_THROUGHPUT_BYTES` | `10485760` | 测速下载的字节数 |
| `PROXYIP_THROUGHPUT_TIMEOUT` | `12` | 单个 IP 吞吐测试总超时，单位秒 |
| `PROXYIP_THROUGHPUT_WORKERS` | `1` | 吞吐并发数；共享带宽会互相拖慢，默认串行保证可比性 |
| `PROXYIP_THROUGHPUT_ABORT_S` | `4` | 采样满多少秒后仍低于门槛就提前放弃 |
| `PROXYIP_THROUGHPUT_ABORT_MBPS` | `0.4` | 提前放弃的吞吐门槛，单位 MB/s |
| `PROXYIP_THROUGHPUT_WEIGHT` | `1.0` | 传输耗时在有效延迟里的权重 |
| `PROXYIP_THROUGHPUT_UNKNOWN_MS` | `20000` | 未测速时按多少毫秒计，保证排在测过速的后面 |
| `PROXYIP_THROUGHPUT_MIN_MBPS` | `1.0` | 当前主 IP 的最低吞吐门槛，单位 MB/s |
| `PROXYIP_THROUGHPUT_MAX_AGE_HOURS` | `72` | 历史吞吐多久后不再兜底 |
| `PROXYIP_THROUGHPUT_CI_WEIGHT` | `0.4` | 吞吐合并时 CI 实测的权重 |
| `PROXYIP_IPV6_ENABLED` | `false`（关闭） | 落地地址族开关。关闭：要求 `supports_ipv4=true`；打开：要求 `supports_ipv6=true`（IPv6 落地），并使用 IPv6 出口作为风险/地区来源。入口地址仍来自现有 IPv4 源 |
| `PROXYIP_PROBE_ONLY` | `0` | 置 `1` 只在本机跑经 edgetunnel Worker 的端到端阶段 4 探测，产出 `docs/probe_local.json`；需要 `EDT_HOST`/`EDT_UUID` |
| `PROXYIP_LOCAL_SOCKS5` | 空（直连） | 阶段 4 可选 SOCKS5 出站，如 `127.0.0.1:7890`（Clash mixed-port）；只在本地 E2E 连接 Worker 时使用 |
| `PROXYIP_LOCAL_PROBE_ENABLED` | `false`（关闭） | 阶段 4 叠加开关；默认关闭，CI 也显式置 `0`。仅手动设为 `1` 时才读取 `method=worker_e2e` 且目标/IPv6 开关匹配的新鲜 `probe_local.json` |
| `PROXYIP_LOCAL_PROBE_WEIGHT` | `0.6` | 阶段 4 RTT 合并权重 |
| `PROXYIP_LOCAL_THROUGHPUT_WEIGHT` | `0.6` | 阶段 4 吞吐合并权重 |
| `PROXYIP_LOCAL_PROBE_MAX_AGE_HOURS` | `168` | `docs/probe_local.json` 超过多少小时就不再采信 |
| `PROXYIP_LOCAL_E2E_SAMPLES` | `2` | 阶段 4 每个候选的 Worker E2E 采样次数 |
| `PROXYIP_LOCAL_E2E_WORKERS` | 同 `EDT_WORKERS`（8） | 阶段 4 并发数 |
| `PROXYIP_LOCAL_E2E_THROUGHPUT_TOP_N` | `30` | 阶段 4 做 E2E 吞吐的候选数（RTT 排序后取前 N；当前主 IP 额外必测） |
| `PROXYIP_LOCAL_E2E_THROUGHPUT_BYTES` | `10485760` | 阶段 4 E2E 下载字节数（10 MiB，与原设计一致） |
| `PROXYIP_LOCAL_E2E_THROUGHPUT_TIMEOUT` | `12` | 阶段 4 E2E 吞吐超时，秒 |
| `PROXYIP_E2E_DOWNLOAD_TARGET` | `cdnjs.cloudflare.com` | 阶段 4 E2E 吞吐目标；必须是经 Worker 可达的 CF 托管站点 |
| `PROXYIP_E2E_DOWNLOAD_PATH` | `/ajax/libs/onnxruntime-web/1.20.1/ort-wasm-simd-threaded.wasm` | 阶段 4 下载路径；含 `{bytes}` 时会替换为下载字节数，固定文件路径则下载到文件结束 |

## 本地运行

需要 Python ≥ 3.12、Node ≥ 22.12。Windows 上把 `python3` 换成 `python`，`scripts/*.py` 需要手动展开。

```bash
# 只生成数据并校验，不碰线上
python3 build_dataset.py
python3 scripts/validate_outputs.py
python3 -m unittest discover -s tests
node --check worker.js
npm ci --ignore-scripts && npx --no-install wrangler deploy --dry-run   # 按锁定版本打包 Worker，不上传

# 可选：阶段 4 经 Worker 的本地端到端探测（默认不参与排序，仅人工诊断）
powershell -ExecutionPolicy Bypass -File .\scripts\local_stage4.ps1 -Socks5 127.0.0.1:7890

# 完整流程：会改线上 KV / DNS / Worker，没有明确需要不要跑
export CLOUDFLARE_ACCOUNT_ID="<Cloudflare Account ID>"
export CLOUDFLARE_API_TOKEN="<Cloudflare API Token>"
export PROXYIP_HMAC_SECRET="<HMAC Secret>"
# 脚本优先调用 node_modules/.bin 里锁定版本的 wrangler（Windows 下解析 wrangler.cmd）；npm ci 失败就不往下跑
npm ci --ignore-scripts && python3 scripts/auto_update.py
```

当前排序以 `sgde-check` 的 Worker 侧探测延迟（`connect_ms + tls_ms + http_ms`）为主，CI 固定 runner 的直连吞吐作为容量项；本机阶段四默认关闭，不再参与排序。`docs/probe_local.json` 只在显式开启 `PROXYIP_LOCAL_PROBE_ENABLED=1` 时才作为可选的本地诊断叠加。

## 已知限制

- **检测单点**：虽然配置了两个接口，目前实际只有 `check.proxyip.cmliussss.net` 能用。上游正在拆分页面与 API，这个域名也可能改成 Snippets；那时需要换接口，或在自己的 Cloudflare 账号部署 CF-Workers-CheckProxyIP 当专用检测接口，再通过 `CHECK_APIS` 指过去。
- **上游证书校验**：上游 2026-10-29 起校验 TLS 叶证书主机名，反代证书的候选会被判失败，有效数比 10 月少了一些。
- **IPv6 开关**：`PROXYIP_IPV6_ENABLED=1` 才筛选 IPv6 落地（`supports_ipv6=true`）；关闭时仍按 IPv4 落地筛选。当前候选入口仍来自 IPv4 源，IPv6 入口地址族不在开关范围内。
- **稳定性历史不分落地族**：`docs/ip_history.json` 按 IP 记录成功率，不区分 IPv4/IPv6 落地；切换 `PROXYIP_IPV6_ENABLED` 后，同一 IP 的旧历史会继续参考，切换后的头几轮稳定性分数可能带有另一族的偏差。
- **测速视角**：主延迟来自 `sgde-check` 的 Worker 侧探测（Cloudflare Worker → ProxyIP → 目标），不包含本机 edtIP 入口；Worker 落点 colo 仍可能随入口变化，但单次分数不会被本机入口延迟直接带偏。CI 吞吐仍从 GitHub 固定 runner 直连 ProxyIP 测，是容量参考，不是 Worker 侧吞吐。本机阶段四默认关闭（含本机入口、单 colo，且依赖 `EDT_HOST`/`EDT_UUID`），仅作可选诊断。阶段 4 吞吐使用 Cloudflare CDN 上的 `cdnjs.cloudflare.com` 约 11 MB wasm 文件并按 10 MiB 预算截断，不是 `speed.cloudflare.com`（后者经 Worker 会超时）；文件 URL 或大小变化会改变吞吐可比性。
- **主 IP 不择优**：见上文 failover。
- **调度延迟**：见上文自动化。
- **每轮都部署**：`wrangler deploy` 无条件执行。
- **ETag**：只有读取 `result_json` 的路径（如 `/current.json`、`/full.json`）支持 `If-None-Match` → 304；文本路径走 KV 快速通道，只带 ETag，不返回 304。
- **`audit.py` 仍调用 `wrangler kv key get`** 读 KV，和同步走 REST API 不一致。
- **仓库膨胀**：每轮都提交 `full.json` 和约 580KB 的 `ip_history.json`。
- Actions 已 pin 到 commit SHA，wrangler 锁在 `package-lock.json`，都由 Dependabot 每月升级（冷却 7 天）。`actions/checkout@v4`、`actions/setup-node@v4` 自身仍会出现 Node 20 运行时弃用警告，不影响结果。
- **Runner 镜像**：`runs-on: ubuntu-latest` 自 2026-11 起开始迁到 Ubuntu 26.04（Python 3.14、OpenSSL 3.5），已验证可正常运行。

## 排障指南

### 1. Action 在 KV 同步阶段失败

常见旧报错：

```text
A request to the Cloudflare API (/memberships) failed. Authentication error [code: 10000]
A request to the Cloudflare API (/accounts) failed. Invalid access token [code: 9109]
```

当前修复方式：

- `scripts/sync_kv.py` 已改为 Cloudflare REST API，bulk 接口一次写全部 15 个 key。
- workflow 必须传入 `CLOUDFLARE_ACCOUNT_ID`。
- 仓库必须配置 `CLOUDFLARE_API_TOKEN` Secret。

另外两类真实报错（2026-12-22 实测）：

- `HTTP 502 Bad Gateway`：Cloudflare API 网关瞬时抖动。脚本已退避重试 3 次（2s/5s/15s），重试耗尽才整轮降级；DNS 同步和 `docs/` 提交不受连坐，下一轮全量重同步。
- `HTTP 429` 且错误码 `10048`（`your account has reached the free usage limit for this operation for today`）：同账号当日 KV 免费写额度（1,000 次/天，00:00 UTC 重置）用满。本仓每轮只写 15 个 key，额度被吃满先查同账号其他 Worker 的 KV 写入，不要靠重试硬闯。

### 2. Action 在 DNS 同步阶段失败

检查：

- API Token 是否有 Zone DNS 编辑权限。
- `PROXYIP_ZONE_NAME` 是否正确。
- `PROXYIP_RECORD_NAME` 是否属于该 Zone。

### 3. Worker 部署失败

检查：

- API Token 是否有 Workers Scripts 编辑权限。
- `wrangler.toml` 的 Worker 名称、KV binding、route/custom domain 是否正确。
- 日志里有没有 `Wrangler requires at least Node.js`：说明 workflow 的 `node-version` 低于 `package.json` 的 `engines`（2026-11-10 PR #20 后曾因 Node 20 连续失败）。
- `npm ci` 是否成功（`package.json` 与 `package-lock.json` 是否一致）。

### 4. Token 认证失败

检查：

- GitHub Secret `PROXYIP_HMAC_SECRET` 是否存在。
- Cloudflare Worker Secret `PROXYIP_SECRET` 是否存在。
- 两者值是否一致。
- 用的是不是 curl 等被拦截的 UA：这类 UA 只认 Bearer Token，不认 Cookie。
- 跨 UTC 零点：前一天的 Token 仍有效，再往前就会被拒绝。

### 5. Actions 变红但线上没切换

先看 `docs/state.json` 的 `status` 和 `failure_count`。`degraded` 表示主 IP 本轮验证失败，下一轮仍失败就会 failover。如果 `failure_count` 一直不涨，说明 git push 失败了（日志会有 `STATE WAS NOT PUSHED`），计数没有被提交。

### 6. 「Generate, validate, and test outputs」失败

先在日志里搜 `checker errors` 和 `checker error sample`（样本只报 `checker#N` 序号、不打接口地址，N 是 `CHECK_APIS` 里的下标）：

- `checker errors: N/N` 加 `all ProxyIP checkers look broken`：检测接口全挂，线上数据没动。看样本里的错误：`connect() is not available in Snippets` 表示**样本里那个接口**已改成 Snippets、不会自己恢复；超时、5xx、429 一般是临时故障，下一轮多半自愈。样本只反映最终停下的接口（全故障时就是最后一个、通常是备用），改 `CHECK_APIS` 前先用下面的 curl 逐个测一遍主接口。
- `docs/all.txt has too few valid IPs`：有效 IP 少于 5 个。若 `checker errors` 不高，说明候选本身大面积失效或上游判定变严，去看候选来源。
- 手动验证接口：对 `CHECK_APIS` 里每个地址跑 `curl "<接口>?proxyip=<当前主 IP>:443"`。返回 JSON 且 `success=true`、`supports_ipv4=true` 说明接口正常、IP 通过了验证（是否收录还要过目标地区过滤和同 ASN 数量上限）；`success=false` 但错误里没有 `connect() is not available` 之类的接口故障特征，只说明这个 IP 没过，接口本身正常，可以换几个 IP 再试；HTTP 错误、超时或 Snippets 报错才是接口故障。

## 仓库结构

| 路径 | 作用 |
|---|---|
| `build_dataset.py` | 收集、预算、验证、Worker 侧延迟/吞吐排序、failover、写 `docs/` |
| `worker.js` | Worker：路由、认证、KV 读取、状态页 |
| `wrangler.toml` | Worker 名、KV binding |
| `scripts/auto_update.py` | CI 编排：同步、部署、验证、审计、提交 |
| `scripts/sync_kv.py` / `sync_dns.py` | Cloudflare REST API 同步 KV / DNS |
| `scripts/validate_outputs.py` | `docs/` 一致性校验（提交前） |
| `scripts/audit.py` | 部署后审计：文件一致性、DNS 解析、线上接口、认证 |
| `tests/` | 排序、历史、failover、候选预算、ASN、Worker 认证、检测接口故障转移与重试预算的单元测试 |
| `allowlist.txt` / `denylist.txt` | 手动候选（可选） |
| `docs/` | 每轮的数据快照，由脚本生成，**不要手改** |
| `docs/probe_local.json` | 旧的本机阶段 4 数据（`method=worker_e2e`）；默认不参与排序，仅作可选诊断，CI 不覆盖 |
| `docs/operations.md` | 运维说明 |
| `docs/archive/` | 2026-06 审计与计划，只作历史参考 |
| `AGENTS.md` | 维护约定和线上操作禁令 |

不进仓库：根目录 `result.json`（含 `all_results` 的调试输出）。

## 历史与归档

KV 同步曾用 `wrangler kv key put`，在 CI 中因 Wrangler 额外请求 `/memberships`、`/accounts` 返回认证错误而失败。现已改为 `scripts/sync_kv.py` 走 Cloudflare REST API，workflow 传入 `CLOUDFLARE_ACCOUNT_ID`，GitHub Secret `CLOUDFLARE_API_TOKEN` 已更新。排障见[第 1 节](#1-action-在-kv-同步阶段失败)。

2026-06 的审计报告与分阶段计划已全部落地，归档在 `docs/archive/`：

- [docs/archive/audit-2026-06-04.md](docs/archive/audit-2026-06-04.md)：项目改进建议报告。
- [docs/archive/implementation-plan-2026-06-04.md](docs/archive/implementation-plan-2026-06-04.md)：当时的分阶段落地计划。注意它指的是安全基线、访问控制、数据质量、Worker 性能，与本文[排序与测速：Worker 侧为主](#排序与测速worker-侧为主)不是同一件事。
- [docs/archive/continue-2026-06-04.md](docs/archive/continue-2026-06-04.md)：历史延续记录。

日常运行与部署以 [docs/operations.md](docs/operations.md) 和本文为准，不要从归档文档推断当前行为。
