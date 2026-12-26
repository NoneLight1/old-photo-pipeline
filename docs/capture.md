# 自动拍摄与换图检测

## 1. 流程

```text
手机固定在支架上，相机打开
        │
电脑通过 ADB：
  点亮屏幕 → 打开相机 → 切专业模式 → 点快门 → 拉回新文件
        │
preview_daemon.py 每 1 秒抓一次手机屏幕
        │
只比较取景中部（64×48 灰度）
        │
画面稳定地换了 → 自动拍一张 → 语音“下一张” → 继续等下一张
```

人只负责换照片；电脑负责检测、按快门、拉文件、语音提示。

## 2. 相关脚本

- `scripts/connect_phone.ps1`：检查 ADB 连接与授权。
- `scripts/shoot_one.ps1`：拍一张，拉回 `data/inbox/`。
- `scripts/auto_capture.ps1`：循环自动拍。
- `src/preview_daemon.py`：常驻取景差分进程，由 `auto_capture.ps1` 启动。
- `scripts/pull_photos.ps1`：只读拉取手机里的最新照片，不删手机文件。

## 3. 参数

```powershell
.\scripts\auto_capture.ps1 -Rotate 0 -Mode 专业
```

常用参数：

| 参数 | 说明 |
|---|---|
| `-Mode 拍照/专业` | 相机模式 |
| `-Rotate 0/90/180/270` | 整批旋转；按你的摆位调 |
| `-RotateMap 文件.csv` | 逐张旋转表，优先级高于自动方向 |
| `-Threshold 8.0` | 与参考帧的差异阈值 |
| `-StableDiff 2.5` | 相邻帧差异上限；小于它才认为画面稳定 |
| `-PollMs 0` | 轮询间隔；0 表示尽量快 |
| `-MaxShots N` | 拍 N 张后退出 |
| `-CaptureNow` | 启动后立刻拍一张 |
| `-AutoOrient` | 人脸自动判向（不推荐，准确率有限） |
| `-OrientCandidates 0,90,180,270` | 自动判向候选角度 |
| `-CameraPackage` | 相机包名，默认 `com.huawei.camera` |
| `-ShutterId` | 快门按钮 resource-id，默认 `<CameraPackage>:id/shutter_button` |
| `-PhotoTabX/-ProTabX/-TabY` | 相机模式标签坐标 |
| `-DefaultShutterX/-DefaultShutterY` | 找不到快门控件时的兜底坐标 |

不同机型/分辨率下，相机 UI 的控件 ID 和坐标可能不同。先跑 `shoot_one.ps1` 验证，必要时用上面参数覆盖。

## 4. 语音提示

- 拍完一张：语音说“下一张”；
- 拍歪/拍空/处理失败：语音提示“这张没拍好，请重拍”；
- 语音用 Windows 的 `System.Speech.Synthesis`，默认尝试 `Microsoft Huihui Desktop`；系统没有中文语音时可能没声音，但不影响拍摄。

## 5. 常见问题

| 现象 | 排查 |
|---|---|
| `adb devices` 为空 | 换能传数据的线；确认 USB 调试、华为“仅充电模式下允许 ADB 调试”已开；设备管理器里 ADB Interface 是否绑定 WINUSB |
| `unauthorized` | 解锁手机，在“允许 USB 调试”弹窗点允许；没弹窗就撤销授权重连 |
| 找不到快门 | 检查 `-CameraPackage`/`-ShutterId`；先单独跑 `shoot_one.ps1` |
| 拍出来是空垫布/半张/手 | 换片太快或手挡画面；这些会在处理阶段标“待核”，后续重拍 |
| 拍出来是横的/倒的 | 不同批次手机存图方向会变；用 `-Rotate` 或 `-RotateMap`，不要依赖人脸自动判向 |
| 拉取失败/中文路径 | ADB 对中文目标路径不稳定；脚本会先拉到英文临时目录再移动 |
| 相机没就绪 | 启动相机后先等 2~3 秒，再切模式/按快门 |
| USB 重新枚举后掉线 | 接口可能从 `MI_02` 变成 `MI_01`，旧 GUID 失效；关掉重插或重新注册驱动 GUID |

`scripts/fix_adb_driver.ps1` 的说明：

- 只处理 Windows 上 `ADB Interface` 绑定 `WINUSB` 但没有注册 ADB 接口 GUID 的情况；
- 需要管理员权限；
- 会写入 `DeviceInterfaceGUIDs` 并重启该设备节点；重启电脑/换 USB 口后可能需要再跑一次；
- 不确定时先手动在设备管理器里检查，不要在有其他重要 USB 设备的机器上盲目执行。

## 6. 注意事项

- 脚本不会删除手机上的照片，只做只读拉取；
- 手机里可能有几千张历史照片，`pull_photos.ps1` 默认只拉最新 40 张；
- 每批拍 30~50 张就拉下来处理一次，确认参数没跑偏再继续；
- 拍摄时手机、支架、灯、垫布、相机参数尽量固定，只换照片。
