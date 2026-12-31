# OpenWSG WPAPI 插件市场（`v1.0.0`）

[English](README.md) | 简体中文

OpenWSG WPAPI 插件市场是基于 **`openwsg/wpapi-sdk`** 构建的 Waves SoundGrid V17+ 插件身份注册表、能力策略门禁与不可变发布台账仓库。

在多人协作（或 AI 辅助开发）的分布式插件开发模式中，各款插件在独立仓库内研发，而本仓库负责在任何版本进入发行台账前守住两条底线：**全局身份绝不冲突**（FourCC、`LicenseGUID`、Bundle 文件名）以及**所有发行包都经过独立的实时安全与密码学溯源核验**——同时市场仓库本身不保存任何插件源码或二进制产物。

> **当前状态：** 早期版本（`v1.0.0`），仍在持续开发中，注册表策略、证据格式与准入门禁尚未稳定，暂不建议直接用于关键现场演出。欢迎提交 PR、反馈问题，也欢迎在更多型号 SoundGrid 服务器与 LV1 / SuperRack 版本下协助实测。
>
> **范围声明：** 本仓库仅包含开源插件市场工具链、注册表规范及一个开源示例插件条目（`SFFL` / `OpenWSG Mini Filter.bundle`），**不包含**任何商业第三方插件二进制，也**不包含**任何绕过、破解或规避 Waves / eMotion LV1 授权验证、激活或 DRM 的代码或工具。

## 架构设计

```text
独立插件仓库（例如 openwsg/wpapi-sdk 内置示例或你的插件仓）
  └── wsg_sdk build --pack-zip ──► <Plugin>-release.zip + provenance.json
                                           │
                                           │  tools/marketplace.py admit / publish
                                           ▼
openwsg/wpapi-marketplace（只存元数据与脱敏证据——零插件源码、零二进制包）
  ├── sdk_lock.json                 锁定校验所用的 openwsg/wpapi-sdk 精确提交
  ├── registry/registry.json        全局 FourCC / GUID / Bundle / 能力注册表 + 退役身份冻结表
  ├── 委托 6 门禁独立验收 ─────────► wsg_sdk.admit.verify_candidate（ELF/PE + 26 钩子实时回放）
  ├── ledger/releases.json          只追加的不可变台账（(plugin_id, version) -> zip_sha256）
  ├── evidence/<ID>/<VER>.json      脱敏后的验收证据（零本机路径）
  └── CATALOG.md                    确定性渲染的插件目录与回滚状态
```

- **源码与二进制隔离**：市场仓既不拉取插件源码，也不提交 `.zip`/`.bundle` 二进制，只对投稿发行包做隔离校验并落盘哈希摘要与脱敏报告。
- **单一权威校验**：市场仓不重复实现 ELF/PE 审计或摘要计算，`tools/marketplace.py` 与 `tools/validate_registry.py` 直接委托 `sdk_lock.json` 锁定的 `wsg_sdk` 完成全部验证。
- **两级 CI 守卫**：PR 先执行无密钥静态守卫（`tools/static_gate.py`、`--static-only` 注册表与目录核验），再拉取锁定版 `openwsg/wpapi-sdk` 跑完完整 Linux + MinGW 端到端验收套件。

## 主要功能

- **全局身份注册与冲突拦截（`registry/registry.json`）**：强制校验 4 字符族/组件 FourCC、UUID `LicenseGUID` 与 `.bundle` 名称全局唯一，拒绝 `TPL0`/`TPLM`/`TPLS` 模板占位符，并永久冻结写入 `"retired"` 的退役身份。
- **能力策略矩阵**：每条活跃插件记录必须声明合法的 `topology` 与 `fault_policy`，显式拦截已废弃字段（`server_dsp_with_win_preview`、`passive_compute`）：

| `topology` | 允许的 `fault_policy` | `async_compute` |
| --- | --- | --- |
| `sample_block` | `bypass_dry`、`mute_smooth` | 缺省或 `false` |
| `causal_window` | `bypass_dry`、`mute_smooth` | 可选 |
| `cross_instance_coeff` | `hold_safe_coeffs` | 可选 |
| `waveform_stream` | `bypass_dry` | `true` |

- **12 字段可信溯源链**：`admit` 与 `publish` 强制要求 `qualification_stage == "release_verified"`，逐一绑定 `plugin_id`、`version`、`source_commit`、`sdk_commit`、`build_profile`、`bundle_sha256`、`zip_sha256`、`contract_sha256`、`fixtures_sha256`、`verifier_sha`、`policy_rev`、`registry_sha256`，并记录经 SDK 核验的 `compatibility`（`min_waves_version`、`waveslib_profile`、`sgs_abi`）。
- **不可变发布、撤回与回滚**：`(plugin_id, version)` 写入 `ledger/releases.json` 后禁止用不同 ZIP 覆盖；`withdraw` 永久封禁问题版本并禁止复用；`rollback` 自动撤回较新版本并将目标历史版本恢复为当前活跃版本。
- **原子落盘与确定性目录**：跨平台文件锁（POSIX `flock` / Windows `msvcrt.locking`）配合同目录临时文件原子替换，确保中途发生 I/O 失败时 `evidence/`、`CATALOG.md` 与 `ledger/releases.json` 不会出现半写脏状态。

## 命令行用法

在 Linux x86-64 上使用 Python 3.11+（`-O -B`）与匹配 `sdk_lock.json` 的 `openwsg/wpapi-sdk` 检出目录运行：

```sh
# 1. 校验注册表、sdk_lock.json 与发布台账
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" validate-registry

# 2. 对候选发行包做只读 6 门禁独立验收（不改台账）
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" admit \
  --zip <Plugin-release.zip> --provenance <provenance.json>

# 3. 验收通过后写入 ledger/releases.json、evidence/ 与 CATALOG.md
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" publish \
  --zip <Plugin-release.zip> --provenance <provenance.json>

# 4. 撤回故障版本或回滚到历史活跃版本
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" withdraw \
  --plugin-id SFFL --version 17.2.0.2 --reason "regression"
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" rollback \
  --plugin-id SFFL --to-version 17.2.0.1 --reason "restore 17.2.0.1"

# 5. 检查 CATALOG.md 确定性一致性
python3 -O -B tools/marketplace.py --sdk "$WPAPI_SDK" render-catalog --check
```

运行仓库卫生检查与全量 Linux + MinGW 端到端测试套（13 组用例、234 项检查，覆盖真实编译、多 `WavesLib` 版本、包篡改、重复 JSON 键、损坏 ZIP、原子回滚及 `TPL0` 拒收）：

```sh
PYTHONPATH="$WPAPI_SDK" python3 -O -B -m wsg_sdk hygiene --repo . --tracked-only
python3 -O -B tests/test_marketplace.py --sdk "$WPAPI_SDK"
```

## 目录结构与配套仓库

- `registry/registry.json` — 活跃插件身份表（当前默认包含开源示例插件 `SFFL` / `OpenWSG Mini Filter.bundle`）与退役身份冻结表。
- `ledger/releases.json` — 只追加不可变发布台账（`evidence/` 存放脱敏验收报告）。
- `CATALOG.md` — 确定性渲染的插件目录。
- `tools/` — `marketplace.py`、`validate_registry.py`、`marketplace_io.py`、`sdk_locate.py`、`static_gate.py`。
- `tests/test_marketplace.py` — 端到端正反例测试套件。

OpenWSG 配套开源仓库（`v1.0.0`，`GPL-3.0-or-later`）：**`openwsg/wpapi-sdk`**、**`openwsg/wpapi-plugin-template`**、**`openwsg/wsg-firmware`**。

## 参与贡献与硬件测试

欢迎提交 PR、反馈问题，或在不同型号 SoundGrid 服务器与 LV1 / SuperRack 版本下补充实测记录。提交前请保持 Python 代码零 `assert`、纯 LF 换行、总行数控制在 960 行预算内，并通过 `tools/static_gate.py` 与 `tests/test_marketplace.py --sdk "$WPAPI_SDK"`。

## 许可证

采用 **GPL-3.0-or-later** 开源协议，完整条款见 [LICENSE](LICENSE)。

*Waves*、*SoundGrid*、*eMotion LV1* 与 *SuperRack* 为 Waves Audio Ltd. 的商标。本项目为独立开源项目，与 Waves Audio Ltd. 无关联或背书关系。
