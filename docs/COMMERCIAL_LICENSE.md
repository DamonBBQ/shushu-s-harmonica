# 商业版单机授权说明（commercial 分支）

> 完整的上架、发货、解绑/吊销与更新发布流程见 [商品版卖家操作指引.md](商品版卖家操作指引.md)。
> 售卖分支为 `商品版`，每次更新后在仓库根目录运行 `发布商品版.bat` 即可提交并推送到 Git。

## 整体架构

- **在线激活服务器**：`https://harmonica-license.app.workbuddy.host/?sharecode=5OFGQKCN6I`
- **卖家管理台**：打开上面的链接即可（输入 `shushu-s-harmonica-server\config.json` 中的 `admin_token`）
- **客户端**：商业版 EXE 内置服务器地址与公钥，私钥只保存在服务器，不打包进客户端。

授权流程：买家打开程序 → 粘贴卖家发的卡密 → 客户端把「卡密 + 本机硬件机器码」提交服务器 → 服务器核验卡密未绑定/未吊销/未过期 → 用私钥签发绑定该机器码的 `DH1` 授权并返回 → 客户端验签后保存到 `%ProgramData%\DeltaHarmonica\license.key`。

**同一张卡密在第二台电脑激活会被服务器直接拒绝**（`CARD_ALREADY_BOUND`），买家转发整个程序文件夹和授权文件也无法运行；配置在线服务器后，客户端禁止本地离线使用卡密，无法靠断网绕过。

## 卖家操作（推荐：在线卡密）

1. 打开管理台，输入管理员口令。
2. 点「生成并入库」，设置张数、有效天数、批次备注，得到一批 `DHK1.` 卡密。
3. 卖出一单发一张卡密给买家即可，无需买家发机器码。
4. 管理台可实时查看每张卡密绑定的机器码与激活日志，并支持：
   - **吊销**：该买家下次启动在线复核时立即失效，需续费/重新购买。
   - **解绑**：买家重装系统或更换主板导致机器码变化后，允许重新激活。
   - **删除**：清理测试或误发记录。
5. 数据保存在 **WorkBuddy 云服务托管 PostgreSQL**（`public.cards` / `public.events`），已开启行级安全策略，仅服务器持有读写凭据；可在云服务面板或管理台 `/api/admin/export` 导出备份。

## 买家激活与离线宽限

- 首次启动粘贴卡密，联网激活一次。
- 之后每次启动做一次在线复核（超时 4 秒，不阻塞体验）；若卡密被吊销/解绑，本地授权会被清除并要求重新激活。
- **断网可用**：30 天内曾在线复核成功即可离线继续使用；超过 30 天未联网验证则要求联网复核一次。
- 重装系统或更换主板后机器码会变，需联系卖家在管理台解绑后重新激活。

## 备用：离线专属激活码（DH1）

`tools/license_tool.py issue --machine <机器码> --buyer <买家> --days 365` 可离线签发锁定单机的 `DH1` 激活码，不依赖服务器，可直接使用；这类码不参与在线吊销。卖家私钥在 `%USERPROFILE%\.delta-harmonica-seller\private_key.json`，服务器目录 `shushu-s-harmonica-server\private_key.json` 也有一份（**两份务必备份，绝不发给买家或打包进客户端**）。

## 售后诊断命令

```
HarmonicaPlayer.exe --machine-code      # 仅输出机器码
HarmonicaPlayer.exe --license-info      # 输出机器码、授权状态、服务器地址
HarmonicaPlayer.exe --online-check      # 立即做一次在线复核
HarmonicaPlayer.exe --activate <卡密>    # 命令行激活（卡密或专属激活码）
```

## 打包与维护

- 客户端打包：`cd shushu-s-harmonica && build_exe.bat --no-pause`（259 项测试含授权测试）。
- 服务器更新：修改 `shushu-s-harmonica-server` 后重新发布该目录；云端数据库数据会保留，不必迁移本地文件。
- 内置更新中心在打包版中关闭，防止买家覆盖授权逻辑。
- 离线客户端仍无法阻止专业逆向者反编译修改 EXE 跳过校验；如需更高强度，可加代码混淆/加壳。


## 防护加固（2026-12 更新）

- 本地授权文件 `license.key` 使用 Windows DPAPI 密封（机器范围 + 机器码派生熵），不再是可读明文。
- 时间回拨标记写入 ProgramData / LocalAppData / 注册表三处并密封。
- 打包时用卖家私钥生成 RSA 签名完整性清单 `_internal/integrity.json`，客户端启动与运行期间校验 EXE/DLL 是否被修改。
- 打包流程最后一步自动运行 `tools/verify_build_integrity.py` 校验清单签名、关键文件哈希、ZIP 内容与 `.sha256`，不通过即中止打包。
- 启动闸门与运行期守护检测调试器/跟踪环境，并定时复检本地授权与在线状态。
- 服务端 `/api/activate`、`/api/validate` 要求 `X-DH-Signature` 客户端请求签名，并启用 IP 限流。
