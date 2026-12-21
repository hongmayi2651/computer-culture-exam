# Docker 镜像部署（Rocky Linux 9）

本文介绍如何在 Rocky Linux 9 上构建本项目镜像，并通过 Docker Compose 启动。应用使用 Gunicorn 运行；题库、实操题素材、管理员配置、考试记录和学生上传文件保存在 Docker 命名卷中。

> 镜像会包含构建时的 `data/questions/`、`data/operations/` 和 `data/materials/`。这些目录中应只放题库和教师提供的实操题素材，不要放学生名单、成绩、上传成果或密码配置。构建上下文中的个人运行数据会由 `.dockerignore` 排除。
>
> 当前 Dockerfile 也会把项目根目录的 `config.json` 复制为镜像内的 `/app/data/config.json`。该文件包含管理员口令等敏感配置：镜像应仅保存在可信的私有仓库或服务器，不要公开推送。

## 1. 前置准备

需要一台固定局域网 IP 的 Rocky Linux 9 服务器，以及 Docker Engine 和 Docker Compose 插件。

安装 Docker Engine（官方 Docker CE 仓库）：

```bash
sudo dnf -y install dnf-plugins-core
sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
sudo dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker version
sudo docker compose version
```

此仓库使用 CentOS 兼容的 Docker CE RPM 仓库；在 Rocky Linux 9 上使用前，先根据组织的软件源策略确认可访问性。若服务器已安装 Docker，可跳过安装步骤。

## 2. 准备项目文件

将项目发布文件放在服务器的同一个目录中，例如 `/opt/computer-culture-exam`。构建目录至少需要：

```text
Dockerfile
.dockerignore
docker-compose.yml
app.py
requirements.txt
templates/
static/
data/questions/
data/operations/
data/materials/
config.json
```

`data/` 通常不提交到 Git，因此从 Git 克隆后，必须把经确认的题库 JSON 和实操题素材目录复制到服务器构建目录。没有这些文件，镜像无法包含本项目的题库和实操题。
`config.json` 也不提交到 Git；要把 Windows 上的管理员密码和考试设置放进镜像，需先将旧服务器的 `config.json` 安全复制到 Linux 构建目录的项目根目录，再构建镜像。现在 Dockerfile 会将它打包进镜像。

迁移时只复制题库和教师素材：

```bash
sudo mkdir -p /opt/computer-culture-exam/data
sudo cp -a /path/to/approved-data/questions /opt/computer-culture-exam/data/
sudo cp -a /path/to/approved-data/operations /opt/computer-culture-exam/data/
sudo cp -a /path/to/approved-data/materials /opt/computer-culture-exam/data/
```

不要把旧服务器完整的 `data/` 或 `config.json` 放入镜像构建目录；学生名单、成绩、考试状态和配置应通过备份恢复到持久化卷（见“备份和迁移”）。

## 3. 构建并启动

在项目目录运行：

```bash
cd /opt/computer-culture-exam
sudo docker compose build
sudo docker compose up -d
```

构建完成后，镜像标签为 `computer-culture-exam:latest`。检查状态和日志：

```bash
sudo docker compose ps
sudo docker compose logs --tail=100 exam
```

在服务器本机验证：

```bash
curl -I http://127.0.0.1:5050/
curl -I http://127.0.0.1:5050/admin
```

然后从教师电脑浏览器访问：

- 学生入口：`http://服务器局域网IP:5050`
- 教师后台：`http://服务器局域网IP:5050/admin`

首次启动会在持久化卷内创建配置，初始管理员密码为 `admin123`，换号口令默认是 `147147`。首次进入后台后立即修改两项口令。

> **已有数据卷的重要说明：** Docker 只会在首次把空命名卷挂载到容器时，将镜像中的 `/app/data/` 初始内容复制进卷。若 `exam-data` 已存在，重建镜像不会覆盖卷内已有的 `config.json`。因此已运行过的服务器即使重新构建并部署新镜像，也需单独把新镜像内的 `/app/data/config.json` 复制到现有卷一次，或按“备份与恢复”流程在数据停机备份后将配置放入卷中。不要删除卷来触发初始化，否则会丢失名单、试卷等数据。

## 4. 配置 Rocky Linux 防火墙

将示例网段 `192.168.1.0/24` 替换为实际教室网段：

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.0/24" port port="5050" protocol="tcp" accept'
sudo firewall-cmd --reload
sudo firewall-cmd --list-rich-rules
```

仅在确实需要时，才对所有来源开放端口：

```bash
sudo firewall-cmd --permanent --add-port=5050/tcp
sudo firewall-cmd --reload
```

不要把本系统直接暴露到公网。

## 5. 数据持久化与命名卷

Compose 将 `/app/data` 挂载到名为 `exam-data` 的 Docker 命名卷。第一次挂载空卷时，Docker 会将镜像 `/app/data` 中的题库、实操题库和素材复制进去；容器重建后，这些数据以及后续产生的配置、学生名单、试卷、成绩和上传文件仍保留在卷中。

查看卷：

```bash
sudo docker volume inspect computer-culture-exam_exam-data
```

卷名由 Compose 项目名决定。若目录名或 `-p` 项目名不同，实际卷名可能不同；可先用以下命令查找：

```bash
sudo docker volume ls
```

**不要为了更新程序而删除卷。** `docker compose down -v` 会删除命名卷及所有考试数据，不要在生产环境使用。

## 6. 备份与恢复

备份前停止容器，避免 JSON 文件在复制过程中更新：

```bash
cd /opt/computer-culture-exam
sudo docker compose stop exam
sudo docker run --rm \
  -v computer-culture-exam_exam-data:/source:ro \
  -v /var/backups:/backup \
  alpine:3.20 \
  sh -c 'tar -czf /backup/computer-culture-exam-data-$(date +%F-%H%M).tar.gz -C /source .'
sudo docker compose start exam
```

把 `/var/backups` 下的备份文件复制到另一台安全设备保存。确认卷名与 `docker volume ls` 的实际结果一致。

恢复时先停止应用，把正确的备份文件解压到卷根目录，然后再启动容器：

```bash
sudo docker compose stop exam
sudo docker run --rm \
  -v computer-culture-exam_exam-data:/target \
  -v /var/backups:/backup:ro \
  alpine:3.20 \
  sh -c 'tar -xzf /backup/备份文件名.tar.gz -C /target'
sudo docker compose start exam
```

恢复会覆盖现有卷内容。执行前请再次核对备份文件和目标卷，并先备份当前卷。

## 7. 升级与镜像导出

### 7.1 升级当前服务器

更新项目程序文件后重新构建、替换容器：

```bash
cd /opt/computer-culture-exam
sudo docker compose build --no-cache
sudo docker compose up -d
sudo docker compose logs --tail=100 exam
```

`exam-data` 命名卷不会因重新构建镜像而删除。题库和素材若已在持久卷中，更新镜像不会覆盖现有卷内版本；需要更新题库时，应在教师后台更新，或按备份、维护流程显式迁移所需文件。

### 7.2 保存并传输镜像

```bash
sudo docker image save computer-culture-exam:latest | gzip > computer-culture-exam.tar.gz
```

在另一台已安装 Docker 的 Rocky Linux 9 服务器加载：

```bash
gzip -dc computer-culture-exam.tar.gz | sudo docker image load
```

镜像只包含应用程序和初始题库/实操素材，不包含命名卷里的学生名单、考试状态、成绩和上传文件。迁移整套系统时还必须单独备份并恢复命名卷。

## 8. 常用命令

```bash
# 查看状态和日志
sudo docker compose ps
sudo docker compose logs -f exam

# 重启或停止
sudo docker compose restart exam
sudo docker compose stop exam
sudo docker compose start exam

# 删除容器和网络，不删除数据卷
sudo docker compose down

# 查看端口
sudo ss -ltnp | grep 5050
```

如需改端口，编辑 `docker-compose.yml` 中的端口映射，例如 `"8080:5050"`。容器仍监听 `5050`，教师和学生改用 `http://服务器IP:8080`，并相应调整防火墙规则。

## 9. 运维注意事项

- 本应用使用 JSON 文件保存业务数据，并以内存锁保护读写；Docker Compose 只启动单个 Gunicorn worker。不要增加 worker 数或横向启动多个副本，否则跨进程锁无法保护 JSON 文件并发写入。
- 防换号识别使用 Flask 的 `request.remote_addr`。本部署不经过反向代理；若前置代理或 NAT 把多台学生机合并为同一个来源地址，系统看到的 IP 也会相同，影响防换号判断。
- 管理员登录会话密钥在应用启动时随机生成，容器重启后教师需要重新登录。
- Linux 容器不支持“打开文件”调用本机 Windows Office 软件；阅卷时请使用“下载文件”功能。浏览器内的图片和 PDF 预览不受影响。
- Docker 命名卷用于持久化数据；不要把数据保存在容器可写层中。
- 首次启动后立即更改默认管理员密码和换号口令，只开放教室局域网访问。
