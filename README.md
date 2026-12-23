# Kronos RU 天然橡胶主力全栈量化监控套件

一套专为 **上期所天然橡胶主力合约（RU）** 打造的极轻量全栈闭环方案：

- **云端推理**：GCP 永久免费 `e2-micro`（1GB RAM + 4GB Swap）定时通过 **天勤 TqSdk** 拉取 `KQ.m@SHFE.ru`，先做右侧趋势初筛（Donchian20 + 量比 + 持仓量 OI + MACD + RSI），触发异动或收盘复盘时运行 **`Kronos-mini`** 推演。
- **数据中台**：**Supabase 免费版**（RLS 保护：后端 `service_role` 写入，手机端 `anon` 只读）。
- **双端原生 App**：
  - **Android（红米 K70）**：无 Gradle 原生 Java + Canvas 绘图构建（`< 100KB`），支持离线缓存与 GitHub Actions 自动出包。
  - **iOS（iPhone 16 Pro）**：纯 SwiftUI 原生零依赖构建，走 GitHub Actions macOS Runner 云端打包 `.ipa`。

---

## 一、快速部署步骤（4 步跑通）

### 1. 初始化 Supabase（2 分钟）
1. 在 Supabase 免费新建项目。
2. 打开左侧 **SQL Editor**，粘贴并执行 `supabase/schema.sql`。
3. 在 **Project Settings -> API** 记录以下 3 个值：
   - `Project URL`（后端 + 手机端都用）
   - `service_role` key（**仅放 GCP `backend/.env`**，切勿填到手机）
   - `anon public` key（填到安卓 / iPhone App 设置页）

### 2. 部署到免费 GCP `e2-micro`（10 分钟）
将本仓库上传到 GCP 主机后执行：

```bash
cd kronos-ru-suite/backend
chmod +x setup_gcp.sh
./setup_gcp.sh
```

编辑密钥配置：

```bash
nano .env
```

首次强制测试（自动下载缓存 `Kronos-mini` 与 `Kronos-Tokenizer-2k`，并写入第一条数据到 Supabase）：

```bash
./run.sh --mode review --force
```

配置精准对齐上期所橡胶交易时段的 `cron`：

```bash
crontab -e
# 参考 backend/crontab.example 粘贴并替换为你的实际路径
```

### 3. 获取 Android APK（红米 K70）与 iOS IPA（iPhone 16 Pro）
将整个 `kronos-ru-suite` 推送到你的 GitHub 私有仓库，GitHub Actions 会自动并行产出：

| 平台 | Workflow 文件 | 产物名称 | 安装方式 |
| :--- | :--- | :--- | :--- |
| **Android** | `.github/workflows/build-android.yml` | `KronosRU-release.apk` | 下载直装红米 K70 或 `adb install -r` |
| **iOS** | `.github/workflows/build-ios.yml` | `KronosRU-unsigned.ipa` | 用 AltStore / SideStore / TrollStore / 爱思自签安装到 iPhone 16 Pro |

### 4. 手机端首次使用
打开 App -> 点击右上角 **设置** -> 填入 `Supabase URL` 与 `Anon Key` -> 点击 **保存并同步**，即可实时查看最新 RU 主力右侧信号、Kronos 未来 1H 推演路径图与历史复盘记录。
