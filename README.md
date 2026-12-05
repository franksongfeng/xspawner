# XSpawner Project

**XSpawner** is a lightweight Python web management platform designed to help developers rapidly build small yet fully-featured asynchronous web services. It combines [**Tornado**](https://www.tornadoweb.org/)'s high-performance asynchronous capabilities with [**PyWebIO**](https://pywebio.readthedocs.io)'s rapid UI components, significantly simplifying the development of modern web applications.


## Key Features

XSpawner provides the following key features:

- **🐍 Full Python Stack**: Both front-end and back-end are developed in pure Python, with no need to switch languages or frameworks.
- **📦 Class as a Service (CaaS)**: Each service is encapsulated as an independent class, making it easy to organize, reuse, and manage.
- **🌐 Simple Lifecycle Management**: Manage service creation, startup, and shutdown through dependency relationships.
- **⚡ Asynchronous Programming**: Powered by Tornado's battle-tested coroutines for high-performance asynchronous processing.
- **🔒 Security Enhancement**: Native support for SSL/TLS certificates to ensure secure communication.
- **🗄️ Database Support**: The storage module supports SQLite and PostgreSQL through Tortoise ORM. The deployment backup script copies the SQLite cluster database and plugin files to the host.

Each service instance has its own store table. `Store.getValues()` reads ungrouped records by default, `addValue()` creates a record, and `updateValue()` updates an existing record. Child configurations use UUID keys in the `Children` group and can be listed with `getValues(agg="Children")`. See the [Store reference](xspawner/docs/TD.md#store) for grouping and return values.

## Use Cases

XSpawner is suitable for the following scenarios:

- **Rapid Prototyping**: Quickly build an asynchronous web service with a UI to validate ideas.
- **Small Management Platforms**: Build lightweight admin tools or internal services.
- **Microservices / Service Orchestration**: Leverage "Class as a Service" and lifecycle management to organize multiple independent services.
- **Asynchronous Task Processing**: Scenarios requiring high-concurrency or asynchronous task handling using Tornado coroutines.


## Docker Deployment

The repository includes one generic Dockerfile for **administrator service clusters**. A cluster is one root administrator plus all services it manages, and runs in a single container. The image is built once and reused by every cluster; the domain/IP, ports and cluster id are passed as runtime environment variables. Docker Compose is not required.

The default build uses Ubuntu 20.04 and Python 3.8. Set `UBUNTU_VERSION=24.04` to build with Ubuntu 24.04 and Python 3.12.

```bash
chmod +x deploy/*.sh
./deploy/build.sh
./deploy/cluster.sh default example.com 8000

# 在线备份 / 删除集群
./deploy/backup.sh default
./deploy/remove.sh default          # 保留数据卷和插件卷
./deploy/remove.sh default --purge  # 同时删除数据卷和插件卷
```

Cluster names match `[a-z0-9_]+`. The Caddy example exposes the administrator at `https://example.com/default/admin/`. For direct HTTP, deploy with `XSPAWNER_SSL=false` and open `http://example.com:8000/`.

Each Worker can proxy requests to its registered child services through `/children/<child-id>/` on the parent URL. For example, use `http://example.com:8000/children/demo/ping` over direct HTTP or `https://example.com/default/admin/children/demo/ping` when the parent is behind Caddy. The built-in proxy supports HTTP, SSE, and WebSocket. See the [child service proxy reference](xspawner/docs/TD.md#子服务代理).

The image can be distributed through your own registry instead of being rebuilt on every host:

```bash
# push to a registry, then pull it on the deployment host
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3
./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3

# or let cluster.sh pull it (XSPAWNER_PULL=always pulls on every deploy)
XSPAWNER_IMAGE=registry.example.com/my-ns/xspawner:1.2.3 \
XSPAWNER_PULL=true \
    ./deploy/cluster.sh default example.com 8000
```

`push.sh` supports multiple tags, `--all-tags`, automatic `docker login` via `XSPAWNER_REGISTRY_USER` / `XSPAWNER_REGISTRY_PASSWORD` (`_FILE`), and `XSPAWNER_PUSH=true ./deploy/build.sh` builds and pushes in one step. Registry addresses must be lowercase and namespaced, and pull by digest (`@sha256:...`) is supported.

See [DOCKER.md](DOCKER.md) for the container model, runtime variables, volumes, optional Caddy setup, registry push/pull, backup/update procedures and security notes.

Container deployment is the only supported deployment model; xspawner ships no bare-metal/systemd helper scripts.


## Project Information

- **License**: Apache-2.0
- **Author**: Song Feng
- **Contact**: 43217183@qq.com
- **Repository**: https://github.com/franksongfeng/xspawner


## Summary

XSpawner is a lightweight web management platform for Python developers. Through the combination of "Full Python Stack + Class as a Service + Asynchronous Programming", it lowers the barrier to building asynchronous web services. It is ideal for scenarios requiring rapid development, deployment, and management of small asynchronous web services, especially for developers familiar with Python who want to avoid the complexity of front-end/back-end separation.

