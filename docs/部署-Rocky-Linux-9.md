# 计算机文化基础期末考试系统 - Rocky Linux 9 部署文档

本文档适用于将本系统部署到 **Rocky Linux 9** 教室服务器。系统基于 Flask，使用 `data/` 下的 JSON 文件存储数据，不需要数据库。

## 1. 部署架构与限制

### 1.1 推荐部署方式

- 操作系统：Rocky Linux 9
- 应用：Python 虚拟环境 + Gunicorn
- 网络：仅供校园局域网使用
- 服务端口：`5050/tcp`
- 管理地址：`http://服务器IP:5050/admin`
- 学生地址：`http://服务器IP:5050`
- 数据目录：`/opt/computer-culture-exam/data`

服务端应使用固定局域网 IP，例如 `192.168.1.10`。

### 1.2 Rocky Linux 部署限制

- 本项目的“打开 Word / Excel / PowerPoint / 图片”功能调用的是 Windows 的 `os.startfile`。在 Rocky Linux 上该功能不可用，请教师使用“下载文件”后在 Windows 电脑上批改。
- 图片和 PDF 在线预览可在浏览器中使用。
- 防换号机制按客户端的 `request.remote_addr` 判断 IP。初始部署应让学生直接连接 Gunicorn，不使用未配置代理信任的反向代理。
- 不建议把端口 `5050` 暴露到公网。

## 2. 安装系统依赖

以拥有 `sudo` 权限的管理员登录，并确认系统已更新：

```bash
sudo dnf -y update
sudo dnf -y install python3 python3-pip python3-devel gcc nginx
python3 --version
```

`nginx` 不是本方案的必需组件。下面的部署使用 5050 端口直接提供服务；不需要且不建议同时配置反向代理。若未来需要反向代理或 HTTPS，应先修改应用以正确处理代理后的真实客户端 IP。

### 2.1 Rocky 防火墙

在仅允许教室局域网访问时，可以限制访问来源，例如 `192.168.1.0/24`：

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.0/24" port port="5050" protocol="tcp" accept'
sudo firewall-cmd --reload
sudo firewall-cmd --list-rich-rules
```

如果教室网络不能确定网段，可先开放所有来源：

```bash
sudo firewall-cmd --permanent --add-port=5050/tcp
sudo firewall-cmd --reload
```

生产环境应优先使用准确的教室网段。

## 3. 部署程序

建议使用专用系统用户和固定目录：

```bash
sudo useradd --system --home /opt/computer-culture-exam --shell /sbin/nologin exam
sudo mkdir -p /opt/computer-culture-exam
```

将完整项目发布包上传到服务器。发布包必须包含：

- `app.py`
- `requirements.txt`
- `templates/`
- `static/`
- `scripts/`
- `data/`
- `config.json`（若已有配置）

其中 `data/` 包含题库、试卷、素材、上传文件和运行状态，是系统运行所必需的数据。

下面假设源码压缩包已上传为 `/tmp/computer-culture-exam.tar.gz`：

```bash
sudo tar -xzf /tmp/computer-culture-exam.tar.gz -C /opt/computer-culture-exam --strip-components=1
sudo chown -R exam:exam /opt/computer-culture-exam
```

如果源码来自新机器且没有完整 `data/` 目录，应先从原服务器复制，不要只部署 Git 源码。原项目的题库、学生、试卷和上传成果都保存在忽略目录 `data/` 中。

创建运行目录和虚拟环境：

```bash
sudo -u exam bash -c '
cd /opt/computer-culture-exam
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
'
```

初始化应用目录：

```bash
sudo mkdir -p \
  /opt/computer-culture-exam/data/exams \
  /opt/computer-culture-exam/data/uploads \
  /opt/computer-culture-exam/data/materials \
  /opt/computer-culture-exam/data/live \
  /opt/computer-culture-exam/data/opened \
  /opt/computer-culture-exam/data/backups
sudo chown -R exam:exam /opt/computer-culture-exam
```

## 4. 首次配置

应用首次启动时会读取 `config.json`；若文件不存在，会使用默认配置并创建默认密码。

首次部署前可在 `config.json` 中确认或设置配置：

```json
{
  "exam": {
    "duration_minutes": 90,
    "pass_score": 60,
    "switch_password": "147147"
  },
  "admin_password": "admin123"
}
```

生产部署必须修改下面两项：

- `admin_password`：教师登录密码
- `exam.switch_password`：更换准考证号的监考口令

密码可以是明文；应用启动后会对管理员密码加盐哈希并自动回写 `config.json`。为了可靠性，建议首次进入管理后台后通过“考试设置”修改口令，不要在有学生考试时修改。

## 5. 配置 systemd 服务

创建服务：

```bash
sudo tee /etc/systemd/system/computer-culture-exam.service >/dev/null <<'EOF'
[Unit]
Description=Computer Culture Exam System
After=network.target

[Service]
Type=simple
User=exam
Group=exam
WorkingDirectory=/opt/computer-culture-exam
Environment=PORT=5050
Environment=EXAM_NO_BROWSER=1
ExecStart=/opt/computer-culture-exam/.venv/bin/gunicorn --bind 0.0.0.0:5050 --workers 1 --threads 8 --timeout 120 --access-logfile - --error-logfile - app:app
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable computer-culture-exam
sudo systemctl start computer-culture-exam
```

不要使用 `python app.py` 作为正式的长期服务；它使用 Flask 开发服务器。Gunicorn 提供更适合服务器部署的进程管理。本系统使用 JSON 文件和进程内锁保护读写，因此应保持单 worker，避免多个 worker 同时写入数据。

检查状态：

```bash
sudo systemctl status computer-culture-exam --no-pager
sudo journalctl -u computer-culture-exam -n 100 --no-pager
```

检查本机和局域网访问：

```bash
curl -I http://127.0.0.1:5050/
curl -I http://服务器实际IP:5050/
```

浏览器访问：

- 学生入口：`http://服务器实际IP:5050`
- 教师后台：`http://服务器实际IP:5050/admin`

## 6. 首次考试准备

1. 浏览器访问 `/admin`。
2. 修改默认管理员密码。
3. 在“考试设置”确认考试时长、及格线和换号口令。
4. 导入班级和学生。
5. 在“选题组卷”选择题目并保存试卷。
6. 在“考试发布”选择试卷和参加考试的班级。
7. 测试至少一台学生机登录、下载素材、上传成果和交卷。
8. 正式考试前确认服务器固定 IP、时钟和防火墙来源网段。

正式考试前建议由教师执行一次完整演练，并使用后续的监考看板确认心跳和设备 IP 正常。

## 7. 数据备份

业务数据全部在下面内容中：

```text
/opt/computer-culture-exam/config.json
/opt/computer-culture-exam/data/
```

考前、考试结束后和升级前应停机备份：

```bash
sudo systemctl stop computer-culture-exam
sudo tar -czf /root/computer-culture-exam-backup-$(date +%F-%H%M).tar.gz \
  -C /opt/computer-culture-exam config.json data
sudo systemctl start computer-culture-exam
```

备份后把 `/root/computer-culture-exam-backup-*.tar.gz` 复制到服务器之外的安全位置。不要只备份数据库，因为本系统没有数据库。

考试进行中不要直接清除或替换 `data/`。恢复备份前应先停止服务，再恢复整个 `data/` 和 `config.json`。

## 8. 升级发布

升级前备份原目录：

```bash
sudo systemctl stop computer-culture-exam
sudo cp -a /opt/computer-culture-exam /opt/computer-culture-exam.backup.$(date +%F-%H%M)
```

然后更新程序文件，但保留现有 `data/` 和 `config.json`：

```bash
sudo rsync -a --exclude='.venv' --exclude='data' --exclude='config.json' \
  /tmp/computer-culture-exam-release/ /opt/computer-culture-exam/
sudo chown -R exam:exam /opt/computer-culture-exam

sudo -u exam bash -c '
cd /opt/computer-culture-exam
source .venv/bin/activate
pip install -r requirements.txt
'

sudo systemctl start computer-culture-exam
sudo systemctl status computer-culture-exam --no-pager
```

升级后立即用 `/admin` 和一台学生机做登录、下载、上传、交卷验证。

## 9. 常用运维命令

```bash
# 启动
sudo systemctl start computer-culture-exam

# 停止
sudo systemctl stop computer-culture-exam

# 重启
sudo systemctl restart computer-culture-exam

# 查看状态
sudo systemctl status computer-culture-exam --no-pager

# 查看实时日志
sudo journalctl -u computer-culture-exam -f

# 查看最近 200 行日志
sudo journalctl -u computer-culture-exam -n 200 --no-pager

# 查看服务端口
sudo ss -ltnp | grep 5050
```

修改端口时需要同时修改：

- systemd 的 `Environment=PORT=5050`
- systemd 的 `--bind 0.0.0.0:5050`
- 防火墙规则

修改后执行：

```bash
sudo systemctl daemon-reload
sudo systemctl restart computer-culture-exam
```

## 10. 故障排查

### 10.1 浏览器无法访问

1. 检查服务：

```bash
sudo systemctl status computer-culture-exam --no-pager
sudo ss -ltnp | grep 5050
```

2. 检查本机：

```bash
curl -I http://127.0.0.1:5050/
```

3. 检查防火墙：

```bash
sudo firewall-cmd --list-ports
sudo firewall-cmd --list-rich-rules
```

4. 检查服务器实际 IP：

```bash
ip addr
```

### 10.2 服务启动失败

查看日志：

```bash
sudo journalctl -u computer-culture-exam -n 200 --no-pager
```

常见原因：

- 虚拟环境路径不存在
- `exam` 用户没有 `data/` 或项目目录的写权限
- 5050 端口已被其他进程占用
- 缺少题库或运行目录

修复权限：

```bash
sudo chown -R exam:exam /opt/computer-culture-exam
sudo chmod 750 /opt/computer-culture-exam
sudo chmod 750 /opt/computer-culture-exam/data
```

### 10.3 忘记管理员密码

停止服务并编辑配置：

```bash
sudo systemctl stop computer-culture-exam
sudo sed -i 's/"admin_password":.*/"admin_password": "admin123"/' /opt/computer-culture-exam/config.json
sudo systemctl start computer-culture-exam
```

更安全的方式是删除配置中的 `admin_password` 行并重启，让应用恢复默认 `admin123`，随后立即修改。

### 10.4 忘记换号口令

在服务器的 `config.json` 中修改：

```json
"switch_password": "新口令"
```

重启服务：

```bash
sudo systemctl restart computer-culture-exam
```

不要在考试进行中修改口令。

### 10.5 防换号提示所有考生来自同一 IP

这通常表示学生流量经过了反向代理、NAT、网络网关或主机代理，且代理地址没有被应用正确识别。

优先确认架构：

- 不使用反向代理时，浏览器应直连服务器 `5050`。
- 不要仅在浏览器中配置代理。
- 如果教室使用统一出口 NAT，同一出口对应多个考生时，系统会按出口 IP 而不是学生机私网 IP 判断。

## 11. 安全建议

- 首次部署后立即修改管理员密码和换号口令。
- 仅开放教室网段，不要公网暴露。
- 固定服务器局域网 IP。
- 考前切断无关外部网络访问。
- 使用 NTP 校准服务器时间。
- 定期备份 `data/` 和 `config.json`。
- 不要把 `data/`、备份包或上传成果放入公开 Web 目录。
