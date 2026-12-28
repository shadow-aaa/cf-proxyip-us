# cf-proxyip-us 维护说明

## 项目定位

本项目用于维护一个 Cloudflare Worker + KV + DNS-only 多条 A 记录（DE、US 各 1 条，JP 由开关决定）的 ProxyIP 分发服务。

核心目标：

- 自动收集、检测、排序 JP/DE/US 方向 ProxyIP 候选；`PROXYIP_IPV6_ENABLED` 默认关闭，打开时按 IPv6 落地（`supports_ipv6=true`）筛选。
- 保持 1 个 DE/US 稳定当前主 IP，并按国家各选 1 个代表 IP。
- 当前主 IP 健康时不频繁切换。
- 当前主 IP 失效后在 DE/US 候选池中从备用池 failover；JP 始终选出来，但不作为主 IP。
- 通过 Worker 分发 current、standby、top5、full、v2ray 等数据。
- 通过 Cloudflare DNS-only A 记录发布实际 ProxyIP 域名：DE、US 始终发布，JP 仅在 `PROXYIP_DNS_INCLUDE_JP` 打开时发布。

工作目录以当前检出的仓库为准（当前为 `C:\Users\leilaomi\Documents\Default Project\cf-proxyip-us`，Windows + PowerShell）。仓库外不存在需要同步维护的副本。

## 重要规则

- 未经明确确认，不要执行线上操作：
  - `wrangler deploy`
  - `scripts/sync_dns.py`
  - `scripts/sync_kv.py`
  - `scripts/auto_update.py`
  - `git push`
- 不要把 Cloudflare API Token、GitHub Token、HMAC Secret 写入仓库、日志、README 或记忆。
- README 示例中只能使用 `<Cloudflare API Token>`、`<HMAC Secret>` 等占位符。
- `docs/full.json`、`docs/ip_history.json`、`docs/state.json` 是数据产物，由脚本生成；改动只应来自脚本，不要手改。
- `docs/probe_local.json` 是旧的本机阶段 4 数据（`method=worker_e2e`）；`PROXYIP_LOCAL_PROBE_ENABLED` 默认 `0`，CI 也显式 `0`，因此它不再参与排序，仅保留作可选人工诊断。CI 的 `git add` 白名单里没有它（不会被覆盖）；旧的 `site=local` 直连文件必须继续忽略。
- 根目录 `result.json` 是中间产物，已 gitignore，不要提交。

## 排序管线（Worker 侧为主）

`build_dataset.py` 每次运行产出排序，细节见 README「排序与测速：Worker 侧为主」：

1. Worker 侧检查延迟（主）：对 `sgde-check` 返回的 `probe_results.<landing_family>.connect_ms + tls_ms + http_ms` 求和写入 `worker_latency_ms`，作为有效延迟的主项；它测的是 Cloudflare Worker → ProxyIP → 目标，不含本机 edtIP 入口。
2. CI TCP+TLS 与抖动：GitHub runner 做 `PROXYIP_PROBE_SAMPLES` 次 TCP+TLS 采样，保留 `rtt_p50_ms`、`rtt_jitter_ms`，用于抖动、采样数和历史稳定性；Worker 侧 timing 缺失时才回退到该 P50 作为延迟。
3. 滚动稳定性历史：读 `docs/ip_history.json` 的 7 天成功率与历史均值，作为稳定性惩罚。
4. 两级筛选与 CI 吞吐：按有效延迟筛出 `PROXYIP_THROUGHPUT_TOP_N` + 当前主 IP，经 ProxyIP 下载 10MB 测 MB/s；吞吐来自固定 GitHub runner，不受本机 edtIP 影响。
5. 本机阶段 4（默认关闭）：`PROXYIP_LOCAL_PROBE_ENABLED` 默认 `0`，CI 也显式设 `0`；`docs/probe_local.json` 不再参与排序，只保留作可选人工诊断。原因是它测的是 `本机 → 当前 edtIP → Worker → ProxyIP → 目标`，包含会变化的入口和单个 Worker colo。Windows 本地脚本 `scripts/local_stage4.ps1` 仍可用：需要经 Clash 时传 `-Socks5 host:port`（对应 `PROXYIP_LOCAL_SOCKS5`），不传则直连 Worker。

先过质量门槛（bot score、地区、延迟、抖动、有效样本数、7 天成功率、`stability.gate_ok`），再按有效延迟升序。吞吐只进有效延迟与当前主 IP 门槛，不进质量门槛。

## 当前实际同步方式

- KV 同步：`scripts/sync_kv.py` 通过 Cloudflare REST API 写入 KV。
- DNS 同步：`scripts/sync_dns.py` 通过 Cloudflare REST API 同步 DNS-only A 记录；`docs/dns-records.json` 为 DE、US，外加开关 `PROXYIP_DNS_INCLUDE_JP=true` 时的 JP，共 2~3 条。
- Worker 部署：`wrangler deploy`。
- GitHub Actions：`.github/workflows/proxyip-auto-update.yml`，cron `*/30 * * * *` UTC，job 超时 45 分钟；部署目标 `PROXYIP_TARGET_COUNTRIES=JP,DE,US`、`PROXYIP_PREFERRED_COLOS=NRT,FRA,IAD`；JP DNS 开关来自手动输入 `include_jp`、仓库变量 `PROXYIP_DNS_INCLUDE_JP`，默认关闭；IPv6 落地开关来自手动输入 `ipv6`、仓库变量 `PROXYIP_IPV6_ENABLED`，默认关闭。job env 带 `PROXYIP_SKIP_GENERATE=1` 用于最后同步步骤。E2E 的 edgetunnel Worker 固定为 `unban.181300.xyz`（workflow env `EDT_HOST_VALUE`），`EDT_UUID` 仅从 GitHub Secret 注入。

KV 同步不再使用 `wrangler kv key put`，避免 CI 中 Wrangler 额外请求 `/memberships`、`/accounts` 时因 token 权限组合导致认证失败。排障见 README「排障指南」。

## 关键文件

| 文件 | 作用 |
|---|---|
| `build_dataset.py` | 候选收集、验证、Worker 侧延迟/吞吐排序、failover、生成 `docs/` 输出 |
| `worker.js` | Worker 路由、认证、API、KV 读取、公开状态页 |
| `scripts/auto_update.py` | CI 端到端自动流程：同步、部署、线上验证、审计、提交 |
| `scripts/sync_kv.py` | 使用 Cloudflare REST API 同步 KV |
| `scripts/sync_dns.py` | 使用 Cloudflare REST API 同步 DNS-only A 记录 |
| `data/cloudflare-ips-v4.txt` | CF 官方 IPv4 段快照，仅在线拉取失败时用于过滤；CF 更新段时整份替换 |
| `scripts/_common.py` | auto_update / audit / sync_kv 共用：HMAC token、fetch、wrangler 路径、按 TOML 读 KV namespace id |
| `scripts/validate_outputs.py` | 本地输出一致性校验 |
| `scripts/audit.py` | 部署后审计 |
| `tests/test_build_dataset.py` | 单元测试：探测、门槛、稳定性历史、吞吐、本地探测、输出形状 |
| `scripts/local_stage4.ps1` | Windows 本地阶段 4 自动脚本：拉取、Worker E2E 探测、可选 Clash SOCKS5、提交推送 |
| `.github/workflows/proxyip-auto-update.yml` | GitHub Actions 定时入口 |
| `wrangler.toml` | Worker、KV binding、Cloudflare 部署配置 |
| `docs/kv-manifest.json` | KV key 与本地文件映射 |
| `docs/operations.md` | 运行与部署说明、所需权限、排障 |
| `docs/archive/` | 2026-06 的审计与阶段计划，已落地归档，不代表当前行为 |
| `README.md` | 面向使用者的完整说明 |
| `AGENTS.md` | 本文件 |

## 修改后必须验证

代码或配置变更后，至少运行（Windows 上 `python3` 若不可用则用 `python`）：

```bash
python3 -m py_compile build_dataset.py scripts/*.py
node --check worker.js
python3 scripts/validate_outputs.py
python3 -m unittest discover -s tests
npm ci --ignore-scripts && npx --no-install wrangler deploy --dry-run
```

改 workflow、`package.json` / `package-lock.json` 或 `scripts/auto_update.py` 后，合并后要手动跑一次 `ProxyIP Auto Update` 确认端到端可用；PR 上的 `ci.yml` 只覆盖到 dry-run，不覆盖线上同步、审计和推送。

PowerShell 不会展开 `scripts/*.py`，需要手动展开：

```powershell
$files = @("build_dataset.py") + (Get-ChildItem scripts\*.py | ForEach-Object { $_.FullName })
python -m py_compile @files
```

如果变更涉及 CI、KV、DNS 或 Worker 部署，需要手动触发 GitHub Actions 验证：

```bash
gh workflow run proxyip-auto-update.yml -R LeilaoMi/cf-proxyip-us --ref main
```

然后查看 run 是否 success：

```bash
gh run list -R LeilaoMi/cf-proxyip-us --limit 5
gh run watch <run-id> -R LeilaoMi/cf-proxyip-us --interval 15 --exit-status
```

## 必需环境变量 / Secrets

GitHub Actions 需要：

- `CLOUDFLARE_ACCOUNT_ID`：Cloudflare Account ID，workflow env 明文传入即可。
- `CLOUDFLARE_API_TOKEN`：GitHub Secret，不得明文提交。
- `PROXYIP_HMAC_SECRET`：GitHub Secret，不得明文提交。
- `EDT_UUID`：GitHub Secret，edgetunnel Worker `unban.181300.xyz` 的 VLESS UUID，不得明文提交。
- `GITHUB_TOKEN`：GitHub Actions 内置。

Cloudflare Worker 需要：

- `PROXYIP_SECRET`：Worker Secret，值应与 `PROXYIP_HMAC_SECRET` 一致。

本地跑完整流程还需要 `CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_ACCOUNT_ID`、`PROXYIP_HMAC_SECRET`；默认没有本地 wrangler 登录态，KV/DNS 走 REST API 不依赖 wrangler。

全部可调环境变量见 README「环境变量」。

## 线上现状

- 分发（Worker）：`https://sgde-edge.1492862824.workers.dev`（README「接口」表里的数据接口及 `/stats`、`/health/full`、`/token` 需签名 Cookie 或 HMAC Token；`/`、`/health`、`/robots.txt` 公开，未匹配的路径直接返回首页）。Cookie + UA 拦截只是防爬减速带，不是访问控制：首页向任何访客签发 Cookie，同样数据也在公开仓库 `docs/` 里。不要在文档、审计或提交说明里把它称为鉴权/保密
- 实际 ProxyIP：`sgde.181300.xyz`，DNS-only A 记录 2~3 条（DE、US 始终存在，JP 由 `PROXYIP_DNS_INCLUDE_JP` 决定），不提供 HTTP 页面
- 健康检查：`https://sgde-edge.1492862824.workers.dev/health`
- KV：15 个 key，见 `docs/kv-manifest.json`
- 检测接口：`CHECK_APIS`，默认 `check.proxyip.cmliussss.net` → `api.check.proxyip.cmliussss.net`；`api.090227.xyz` 已失效移除。接口变化先看 README「验证」和「排障指南 6」
- 当前主 IP、候选数量、延迟、吞吐以 `current.txt` 和 `status` 为准，不要写死在文档里
