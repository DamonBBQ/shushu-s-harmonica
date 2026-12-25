# 商业版单机授权说明（commercial 分支）

## 授权机制

- **硬件指纹绑定**：首次运行采集主板 UUID、Windows MachineGuid、CPU ID、系统盘序列号，生成 16 位机器码 `XXXX-XXXX-XXXX-XXXX`。不同电脑机器码不同。
- **RSA-2048 / SHA-256 签名激活码**：激活码由卖家私钥签发，客户端仅内置公钥，买家无法自行伪造。
- **授权文件不随程序转发**：激活码保存在 `%ProgramData%\DeltaHarmonica\license.key`，不在程序目录内。买家把整个程序文件夹发给别人，对方机器上没有授权；即使把授权文件一起复制过去，也会因机器码不匹配被拒绝启动。
- **禁用内置更新中心**：打包后的商业版关闭程序和曲库在线更新，防止买家通过「检查更新」用开源版覆盖授权模块（也避免本地文件被安全软件锁定）。
- **时间回拨检测**：记录上次运行日期，防止改系统时间无限续期。

## 卖家操作

1. 私钥默认保存在 `%USERPROFILE%\.delta-harmonica-seller\private_key.json`。**绝不发送给买家、绝不提交到公开仓库、绝不打包进 EXE**。
2. 用 `build_exe.bat --no-pause` 打包，把 `dist\HarmonicaPlayer` 整目录（含 `scores\`）压缩发给买家。
3. 买家首次打开程序会看到「商业版激活」窗口，把本机机器码发给你。
4. 签发激活码：
   ```
   python tools/license_tool.py issue --machine XXXX-XXXX-XXXX-XXXX --buyer 买家名 --serial 订单号 --days 365
   ```
   永久授权加 `--permanent`，批量签发用 `batch --file machines.txt`。
5. 把激活码发给买家，粘贴进激活窗口即可。

## 买家激活

打开程序 → 复制机器码发给卖家 → 收到激活码后粘贴点击「激活并启动」。重装系统或更换主板后机器码会变，需联系卖家重新签发。

## 售后诊断

```
HarmonicaPlayer.exe --machine-code     # 仅输出机器码
HarmonicaPlayer.exe --license-info     # 输出机器码、授权状态、在线更新开关
HarmonicaPlayer.exe --activate <激活码> # 命令行激活（远程协助用）
```

## 防护边界

- 能有效阻止**转发程序、复制授权文件、伪造激活码、改时间续期**，满足「一份软件只能用一台电脑」。
- 纯离线客户端无法阻止专业逆向者反编译修改 EXE 跳过校验；如需防破解，可加代码混淆/加壳或改为在线激活服务器。
- 离线授权不支持实时吊销；如需要吊销，可后续增加在线校验或黑名单更新机制。
