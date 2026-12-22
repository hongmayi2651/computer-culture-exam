# 《计算机文化基础》考试系统 · Rocky Linux 9 直接部署文档（非 Docker、systemd 按需启动）

适用于 **不使用 Docker**，在 Rocky Linux 9 服务器上以 Python 虚拟环境 + Gunicorn 运行，并注册为 **systemd 服务但不开机自启**：需要考试时执行 `systemctl start` 开启，考完 `systemctl stop` 关闭。系统基于 Flask，全部业务数据保存在 `data/` 下的 JSON 文件中，**不需要数据库**。

- 学生入口：`http://服务器IP:5050`
- 教师后台：`http://服务器IP:5050/admin`
- 默认管理员密码：`admin123`（首次部署后必须修改）
- 默认换号口令：`147147`（首次部署后必须修改）

---

## 1. 部署架构与硬性约束

```text
学生机 / 教师电脑
      │  HTTP :5050（仅教室局域网）
      ▼
Rocky Linux 9 服务器
  └─ systemd 服务 computer-culture-exam（未 enable，手动 start/stop）
       └─ Gunicorn (1 worker, 16 threads) 监听 0.0.0.0:5050
            └─ /opt/computer-culture-exam
                 ├─ app.py / templates / static
                 ├─ config.json（默认读此路径，可用 EXAM_CONFIG_FILE 覆盖）
                 └─ data/（题库、试卷、名单、成绩、上传文件、心跳）
```

必须知道的 4 条约束：

| 约束 | 原因 |
|---|---|
| **Gunicorn 必须单 worker**（`--workers 1 --threads 16 --timeout 300`） | 应用用进程内 `RLock` + JSON 原子写入保护数据；多 worker 会并发写坏数据。线程数决定可同时流式上传/下载的文件数，见第 7.4 节 |
| **不要加 Nginx / 反向代理** | 防换号替考按 `request.remote_addr` 识别机器；反代或未做处理的 NAT 会把多人合并成同一来源 IP |
| **不要暴露到公网** | 仅允许教室网段访问 5050 |
| **“打开”Office 文件功能在 Linux 上不可用** | 该功能调用 Windows 的 `os.startfile`；Linux 上阅卷请用“下载文件”，图片/PDF/TXT 仍可在线预览 |

补充：每次启动会话密钥随机生成，**重启进程后教师需要重新登录后台**；考试中的学生按试卷 ID 继续作答，答案每 10 秒自动保存，不受影响。

---

## 2. 系统准备

以有 `sudo` 权限的管理员登录服务器（以下用 `exam` 作为运行用户）：

```bash
# 确认系统版本
cat /etc/rocky-release

# 更新系统
sudo dnf -y update

# 安装 Python 3（Rocky 9 自带 3.9+，不需要 gcc / python3-devel / nginx）
sudo dnf -y install python3 python3-pip

# 时间同步（考试倒计时依赖服务器时钟，必须校准）
sudo dnf -y install chrony
sudo systemctl enable --now chronyd
chronyc tracking
```

固定服务器局域网 IP（如 `192.168.1.10`）：

```bash
ip -br addr                # 确认当前网卡名与地址
# 如需静态 IP，按实际网卡名与网段修改后执行：
# sudo nmcli con mod "System eth0" ipv4.addresses 192.168.1.10/24 ipv4.gateway 192.168.1.1 ipv4.dns 223.5.5.5 ipv4.method manual
# sudo nmcli con up "System eth0"
```

---

## 3. 防火墙与 SELinux

### 3.1 防火墙（firewalld）

```bash
sudo systemctl enable --now firewalld
sudo systemctl status firewalld --no-pager
```

只放行教室网段访问 5050（把 `192.168.1.0/24` 换成实际教室网段）：

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.0/24" port port="5050" protocol="tcp" accept'
sudo firewall-cmd --reload
sudo firewall-cmd --list-all
```

无法确定固定网段时，才退而求其次开放所有来源（生产环境优先用准确网段）：

```bash
sudo firewall-cmd --permanent --add-port=5050/tcp
sudo firewall-cmd --reload
```

### 3.2 SELinux

保持默认 `enforcing` 即可：

```bash
getenforce
```

若出现权限拒绝（`Permission denied` / `AVC`），用审计日志定位，不要直接关闭 SELinux：

```bash
sudo ausearch -m avc -ts recent
```

> systemd 启动的是 `/opt/computer-culture-exam/.venv/bin/gunicorn`，不在 `/home` 下，默认策略通常允许直接执行；若被拦截，优先检查 `.venv` 与 `data/` 的属主和权限，而不是关闭 SELinux。

---

## 4. 部署程序目录

### 4.1 创建运行用户与目录

```bash
sudo useradd --system --home-dir /opt/computer-culture-exam --shell /sbin/nologin exam
sudo mkdir -p /opt/computer-culture-exam
```

### 4.2 上传项目文件

在旧电脑上打包项目（先确认本机数据是最终要用的数据）。需要带到服务器的内容：

```text
app.py
ai_grade.py
requirements.txt
templates/
static/
scripts/
config.json            # 可选：已有配置（含管理员密码、时长、及格线、换号口令）
data/
  ├─ questions/        # 理论题库（5 个模块 JSON）
  ├─ operations/       # 实操题库（4 个模块 JSON）
  ├─ materials/        # 实操题素材附件
  └─ 其余运行数据（students.json、papers.json、exam_state.json、records.json、uploads/ 等）
```

`data/` 下已有名单、试卷、成绩、上传文件可整体迁移；**全新部署可以只带 `questions/`、`operations/`、`materials/`，其余由系统运行时生成**。若正是考试进行中，不要在开考期间迁移，先停旧服务再拷贝。

上传并解压（假设压缩包为 `/tmp/computer-culture-exam.tar.gz`，包内最外层有一个项目文件夹）：

```bash
sudo tar -xzf /tmp/computer-culture-exam.tar.gz -C /opt/computer-culture-exam --strip-components=1
```

> 注意：`--strip-components=1` 仅当压缩包最外层有项目文件夹时使用；直接打包目录内文件时去掉该参数。

### 4.3 初始化运行目录

Gunicorn 不会执行 `app.py` 的 `__main__` 块，运行目录必须手工建好：

```bash
sudo mkdir -p \
  /opt/computer-culture-exam/data/exams \
  /opt/computer-culture-exam/data/uploads \
  /opt/computer-culture-exam/data/materials \
  /opt/computer-culture-exam/data/live \
  /opt/computer-culture-exam/data/opened \
  /opt/computer-culture-exam/data/backups
sudo chown -R exam:exam /opt/computer-culture-exam
sudo chmod 750 /opt/computer-culture-exam /opt/computer-culture-exam/data
```

`data/` 与 `config.json` 必须对 `exam` 用户可写（应用运行中会原子写这些文件）。

---

## 5. Python 虚拟环境与依赖

```bash
sudo -u exam bash -c '
cd /opt/computer-culture-exam
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip list
'
```

`requirements.txt` 内容：

```text
flask>=2.2
gunicorn>=23.0.0; platform_system == "Linux"
```

Linux 上会同时安装 Flask 与 Gunicorn。确认安装成功：

```bash
ls -l /opt/computer-culture-exam/.venv/bin/gunicorn
```

---

## 6. 配置文件 `config.json`

应用读取配置的规则：

1. 若设置了环境变量 `EXAM_CONFIG_FILE`，使用该路径；
2. 否则读 `/opt/computer-culture-exam/config.json`（与 `app.py` 同目录）。

推荐直接放在 `/opt/computer-culture-exam/config.json`。

- 文件不存在时，应用用默认值启动并写入该路径，因此**该路径必须对 `exam` 可写**。
- `admin_password` 可写明文或哈希（`sha256$盐$哈希`）；启动时检测到明文会自动哈希并回写，属于正常现象。
- 修改口令优先在后台页面操作，不要在学生考试进行中修改。

最小配置样例（首次部署）：

```json
{
  "exam": {
    "duration_minutes": 90,
    "pass_score": 60,
    "switch_password": "改成你的监考口令"
  },
  "admin_password": "改成你的强密码"
}
```

> 其余字段（`theory_weight`、`modules`、`counts`、`operation_counts`、`ai`）由应用自动补齐默认值，无需手写。试卷各题分值在后台“选题组卷”里逐题设置，不依赖权重字段。

**AI 阅卷配置**：优先在后台“系统设置 → AI 阅卷设置”里填写并启用；配置会以明文 API Key 写入 `config.json`，务必保持 `chmod 600` 与 `exam` 属主。启用后服务器需要能访问所配置的 API 地址（公网 HTTPS），学生成果会被发送到该服务商，请按学校数据安全要求决定是否启用。AI 预评需要后台批改时手动触发，不影响学生考试期间的使用。

设置配置文件权限（含口令信息）：

```bash
sudo chmod 600 /opt/computer-culture-exam/config.json
sudo chown exam:exam /opt/computer-culture-exam/config.json
```

---

## 7. 注册 systemd 服务（仅手动开启，不开机自启）

服务文件只用来方便地 `start / stop / restart / 看日志`，**不执行 `enable`**，服务器重启后不会自动运行，符合“用的时候才开”。

### 7.1 创建单元文件

```bash
sudo tee /etc/systemd/system/computer-culture-exam.service > /dev/null <<'EOF'
[Unit]
Description=Computer Culture Exam System (Flask + Gunicorn)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=exam
Group=exam
WorkingDirectory=/opt/computer-culture-exam
Environment=EXAM_NO_BROWSER=1
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/computer-culture-exam/.venv/bin/gunicorn \
    --bind 0.0.0.0:5050 \
    --workers 1 \
    --threads 16 \
    --timeout 300 \
    --access-logfile - \
    --error-logfile - \
    app:app
Restart=on-failure
RestartSec=5
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
EOF
```

说明：

- `Restart=on-failure`：进程异常退出（非手动 `systemctl stop`）时 5 秒后自动拉起；不需要可改成 `Restart=no`。
- `--access-logfile - --error-logfile -`：日志交给 systemd，用 `journalctl` 查看。
- `ExecStart` 里的固定监听地址：如需只监听固定局域网 IP（服务器有多网卡时），把 `--bind 0.0.0.0:5050` 改为 `--bind 192.168.1.10:5050`；本机验证改用该 IP，防火墙规则不变。改端口同理，同步改防火墙。

### 7.2 加载并确认“未启用自启”

```bash
sudo systemctl daemon-reload
sudo systemctl disable computer-culture-exam 2>/dev/null || true   # 确保不会开机自启
systemctl is-enabled computer-culture-exam || echo "未设置开机自启（正确）"
```

### 7.3 启动与停止

```bash
# 开考前启动
sudo systemctl start computer-culture-exam

# 查看状态（应看到 active (running)）
sudo systemctl status computer-culture-exam --no-pager

# 考完关闭
sudo systemctl stop computer-culture-exam
```

常用操作：

| 操作 | 命令 |
|---|---|
| 启动 | `sudo systemctl start computer-culture-exam` |
| 停止 | `sudo systemctl stop computer-culture-exam` |
| 重启（改了配置/代码后） | `sudo systemctl restart computer-culture-exam` |
| 状态 | `sudo systemctl status computer-culture-exam --no-pager` |
| 实时日志 | `sudo journalctl -u computer-culture-exam -f` |
| 最近 200 行日志 | `sudo journalctl -u computer-culture-exam -n 200 --no-pager` |

> 不要执行 `sudo systemctl enable computer-culture-exam`，否则服务器重启会自动开考服务，违背“按需开启”。
> 每次 `start / restart` 后会话密钥变化，教师需重新登录后台；考试中的学生继续作答不受影响。

### 7.4 注意事项

- 不要用 `python app.py` 作为服务器运行方式（Flask 开发服务器，性能与稳定性差）；统一用 systemd 里的 Gunicorn。
- 不要用 root 运行服务；单元文件已指定 `User=exam`。
- 不要增加 `--workers` 数量；需要更高并发只调 `--threads`（16 可支撑约 16 个同时进行的上传/下载流）。
- `--timeout 300` 防止大附件下载或慢网络上传超过 120 秒时被 Gunicorn 杀掉 worker；不要调回 120。
- 上传逻辑已改为“锁外读请求体与写临时文件”，单个慢上传不再阻塞其他学生的心跳与下载；心跳也改为锁外写自己的监考文件。
- 服务运行期间 `data/` 由进程原子写，勿手工改正在使用的 JSON。

---

## 8. 验证部署

### 8.1 进程与端口

```bash
sudo systemctl is-active computer-culture-exam      # 期望 active
sudo ss -ltnp | grep 5050
ps -ef | grep "[g]unicorn.*app:app"
```

应看到 Gunicorn 正在监听 `0.0.0.0:5050`（或指定的固定 IP）。

### 8.2 本机访问

```bash
curl -I http://127.0.0.1:5050/
curl -I http://127.0.0.1:5050/admin
```

预期：学生首页返回 `200 OK`；`/admin` 未登录返回 `302` 跳转登录页，均属正常。（若 `--bind` 指定了局域网 IP，把 `127.0.0.1` 换成该 IP。）

### 8.3 局域网验证

教师电脑浏览器访问：

- 学生入口：`http://服务器实际IP:5050`
- 教师后台：`http://服务器实际IP:5050/admin`

用默认密码 `admin123` 登录后，**立即修改管理员密码和换号口令**。

### 8.4 正式考试前完整演练

1. 后台“考试发布 → 考试设置”：确认时长、及格线、换号口令并保存。
2. “班级管理”：导入测试学生（`学号,姓名,班级`）。
3. 确认题库与素材在位；可选执行 `/opt/computer-culture-exam/.venv/bin/python /opt/computer-culture-exam/scripts/check_bank.py` 校验题库完整性。
4. “选题组卷”：选择理论题与实操题，逐题设分，保存试卷。
5. “试卷预览”：核对题号、分值与排版，测试打印/另存 PDF。
6. “考试发布”：选择测试班级并“发布此试卷”。
7. 学生机访问入口：登录 → 下载素材 → 上传一个成果文件 → 交卷 → 看到“交卷成功”页。
8. 教师端“实时监考”：确认能看到该学生 IP、状态与心跳；“成绩管理”：批改实操题（逐条评分要点输入小分）、查看解析页、导出成绩 CSV。
9. 演练后：学生端“收卷并结束考试”，删除测试成绩记录。

### 8.5 验证开机不自启

```bash
sudo reboot
# 重启后执行：
systemctl is-enabled computer-culture-exam   # 期望 disabled
systemctl is-active computer-culture-exam    # 期望 inactive
```

---

## 9. 数据备份与恢复

业务数据全部在：

```text
/opt/computer-culture-exam/config.json
/opt/computer-culture-exam/data/
```

### 9.1 备份

先停止服务，再打包：

```bash
sudo systemctl stop computer-culture-exam
sudo tar -czf /root/computer-culture-exam-$(date +%F-%H%M).tar.gz \
  -C /opt/computer-culture-exam config.json data
```

完成后按需 `sudo systemctl start computer-culture-exam`。把备份文件复制到服务器以外的安全位置。**考试进行中不要停服或直接克隆 `data/`**。

### 9.2 恢复

先确认服务已停止，再恢复：

```bash
sudo systemctl stop computer-culture-exam
sudo tar -xzf /root/computer-culture-exam-YYYY-MM-DD-HHMM.tar.gz -C /opt/computer-culture-exam
sudo chown -R exam:exam /opt/computer-culture-exam/config.json /opt/computer-culture-exam/data
```

恢复前先确认备份文件正确，并备份当前数据作为退路。恢复会覆盖现有 `config.json` 与 `data/`。

### 9.3 清空成绩重新开考

先停止服务并备份，再按需清理：

```bash
sudo -u exam rm -f /opt/computer-culture-exam/data/records.json
sudo -u exam rm -rf /opt/computer-culture-exam/data/uploads/*
```

再重新启动服务。如只需重新开一场考试，**不需要删除任何文件**：收卷后直接发布另一份试卷即可，场次按 `session_id` 隔离。

---

## 10. 升级发布

```bash
# 1) 停止服务并整体备份
sudo systemctl stop computer-culture-exam
sudo cp -a /opt/computer-culture-exam /opt/computer-culture-exam.backup.$(date +%F-%H%M)

# 2) 更新程序文件，保留现有 data/ 与 config.json
sudo rsync -a --exclude='.venv' --exclude='data' --exclude='config.json' \
  /tmp/computer-culture-exam-release/ /opt/computer-culture-exam/

# 3) 如需更新依赖
sudo -u exam bash -c '
cd /opt/computer-culture-exam
source .venv/bin/activate
pip install -r requirements.txt
'

# 4) 修正权限
sudo chown -R exam:exam /opt/computer-culture-exam
sudo chmod 600 /opt/computer-culture-exam/config.json

# 5) 启动
sudo systemctl start computer-culture-exam
```

> 若修改了 systemd 单元文件（如端口），先 `sudo systemctl daemon-reload` 再启动。

升级后立即用 `/admin` 和一台学生机验证登录、下载、上传、交卷。

题库与素材：

- 日常在后台“题库管理 / 操作题库”维护即可；
- 批量替换 JSON/素材时停止服务，覆盖 `data/questions/`、`data/operations/`、`data/materials/` 对应文件，再启动；
- 已发布且进行中的考试使用发布时的题目快照，不受题库修改影响。

---

## 11. 常用命令

```bash
# 启动 / 停止 / 重启
sudo systemctl start computer-culture-exam
sudo systemctl stop computer-culture-exam
sudo systemctl restart computer-culture-exam

# 状态与日志
sudo systemctl status computer-culture-exam --no-pager
sudo journalctl -u computer-culture-exam -f
sudo journalctl -u computer-culture-exam -n 200 --no-pager

# 确认未开机自启
systemctl is-enabled computer-culture-exam

# 进程与端口
ps -ef | grep "[g]unicorn.*app:app"
sudo ss -ltnp | grep 5050

# 本机健康检查
curl -I http://127.0.0.1:5050/

# 临时测试题库完整性
sudo -u exam /opt/computer-culture-exam/.venv/bin/python /opt/computer-culture-exam/scripts/check_bank.py
```

---

## 12. 故障排查

### 12.1 启动失败

```bash
sudo systemctl status computer-culture-exam --no-pager
sudo journalctl -u computer-culture-exam -n 100 --no-pager
```

常见原因：

- `config.json` 或 `data/` 对 `exam` 用户不可写（`Permission denied`）；
- 5050 被占用：`sudo ss -ltnp | grep 5050`（常见是之前手工起的 Gunicorn 未退，或另一个实例已在跑：`ps -ef | grep "[g]unicorn"`）；
- 虚拟环境路径错误或依赖未装（检查 `.venv/bin/gunicorn`）；
- 缺 `data/questions/`、`data/operations/`、`data/materials/`；
- 单元文件写错（`ExecStart` 路径、换行符）：`sudo systemd-analyze verify /etc/systemd/system/computer-culture-exam.service`；
- 误开多 worker。

权限修复：

```bash
sudo chown -R exam:exam /opt/computer-culture-exam/config.json /opt/computer-culture-exam/data
```

### 12.2 局域网打不开

```bash
sudo systemctl status computer-culture-exam --no-pager
sudo ss -ltnp | grep 5050
curl -I http://127.0.0.1:5050/
sudo firewall-cmd --list-all
ip -br addr
```

依次确认：服务 active、监听 `0.0.0.0:5050` 或服务器局域网 IP、防火墙放行教室网段、浏览器访问的是服务器实际 IP。

### 12.3 忘记管理员密码

先停止服务，把 `config.json` 的 `admin_password` 改为明文，再启动服务登录修改：

```bash
sudo systemctl stop computer-culture-exam
sudo python3 - <<'PY'
import json
p = "/opt/computer-culture-exam/config.json"
cfg = json.load(open(p, encoding="utf-8"))
cfg["admin_password"] = "admin123"
json.dump(cfg, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PY
sudo chown exam:exam /opt/computer-culture-exam/config.json
sudo chmod 600 /opt/computer-culture-exam/config.json
sudo systemctl start computer-culture-exam
```

启动时应用会把明文自动转为哈希并回写。登录后立即改成新密码。

### 12.4 忘记换号口令

后台只显示“已设置/未设置”，不会回显口令。改法：停止服务，编辑 `/opt/computer-culture-exam/config.json` 中的 `exam.switch_password`，保存后重新启动（考试进行中不要改）。

### 12.5 阅卷时“打开”没反应

Linux 服务器无法调用本机 Word / Excel / PowerPoint / 图片查看器，属预期行为。请点“下载”后在教师电脑批改；图片、PDF、TXT 预览不受影响。

### 12.6 监考提示所有考生同一 IP / 频繁换号告警

说明学生流量经过代理、NAT 或网关，`remote_addr` 不是学生机真实地址。优先确认学生机**直连服务器 5050**，不要配置浏览器代理、不要前置 Nginx；若为统一出口 NAT，系统只能按出口 IP 判断，需人工核对。

### 12.7 重启服务后教师后台掉登录

会话密钥每次启动随机生成，属于正常安全行为；重新登录 `/admin` 即可。

---

## 13. 安全建议

- 首次部署后立即修改 `admin_password` 与 `switch_password`。
- 仅开放教室局域网访问 5050，禁止暴露公网；不要把 `data/`、备份包放进 Web 可访问目录。
- 固定服务器局域网 IP，使用 chrony 校时；考前切断无关外网访问。
- 不要增加 Gunicorn worker 数；不要用 `python app.py` 作为运行方式。
- 保持 `config.json` 为 `600` 且属主为 `exam`；备份包同样注意保密。
- 定期停止服务备份 `data/` 与 `config.json`，并把备份复制到另一台设备。
- 不要 `systemctl enable`；考完及时 `sudo systemctl stop computer-culture-exam`，避免长期暴露在网络上。
