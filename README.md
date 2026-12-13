# XSpawner Project

**XSpawner** is a lightweight Python web management platform designed to help developers rapidly build small yet fully-featured asynchronous web services. It combines [**Tornado**](https://www.tornadoweb.org/)'s high-performance asynchronous capabilities with [**PyWebIO**](https://pywebio.readthedocs.io)'s rapid UI components, significantly simplifying the development of modern web applications.


## Key Features

XSpawner provides the following key features:

- **🐍 Full Python Stack**: Both front-end and back-end are developed in pure Python, with no need to switch languages or frameworks.
- **📦 Class as a Service (CaaS)**: Each service is encapsulated as an independent class, making it easy to organize, reuse, and manage.
- **🌐 Simple Lifecycle Management**: Manage service creation, startup, and shutdown through dependency relationships.
- **⚡ Asynchronous Programming**: Powered by Tornado's battle-tested coroutines for high-performance asynchronous processing.
- **🔒 Security Enhancement**: Native support for SSL/TLS certificates to ensure secure communication.
- **🗄️ Database Support**: The storage module uses SQLite through Tortoise ORM. The deployment backup script copies the cluster database and app files to the host.

Each service instance has its own store table. `Store.getValues()` reads ungrouped records by default, `addValue()` creates a record, and `updateValue()` updates an existing record. Child configurations use UUID keys in the `Children` group and can be listed with `getValues(agg="Children")`. See the [Store reference](xspawner/docs/TD.md#store) for grouping and return values.

`Config.app` names a web application (the built-in `administrator` or a user-provided app). Use `--app` on the command line and `XSPAWNER_APP` in the container environment.

## Use Cases

XSpawner is suitable for the following scenarios:

- **Rapid Prototyping**: Quickly build an asynchronous web service with a UI to validate ideas.
- **Small Management Platforms**: Build lightweight admin tools or internal services.
- **Microservices / Service Orchestration**: Leverage "Class as a Service" and lifecycle management to organize multiple independent services.
- **Asynchronous Task Processing**: Scenarios requiring high-concurrency or asynchronous task handling using Tornado coroutines.


## Docker Deployment

XSpawner is intended for LAN deployments. The repository includes one generic Dockerfile for **root-service clusters**. A cluster is one root service plus the multi-level child services it manages, and runs in a single container. Child services, including leaf services, inherit `Manager`; a leaf service simply does not register child services. The image is built once and reused by every cluster; the domain/IP, ports and cluster id are passed as runtime environment variables. Docker Compose is not required.

The default build uses Ubuntu 20.04 and Python 3.8. Set `UBUNTU_VERSION=24.04` to build with Ubuntu 24.04 and Python 3.12.

```bash
chmod +x deploy/*.sh
./deploy/build.sh
./deploy/cluster.sh default 192.168.1.10 8000

# Back up a running cluster or remove it
./deploy/backup.sh default
./deploy/remove.sh default          # Keep the data and app volumes
./deploy/remove.sh default --purge  # Also delete the data and app volumes
```

Cluster names match `[a-z0-9_]+`. Open `http://192.168.1.10:8000/` on the LAN, using your deployment host's IP address or LAN hostname.

XSpawner defaults to the built-in `administrator` app (the `Administrator` class) for the root service. It only runs in that role. It serves the management UI at `/` and proxies requests to registered child services at any depth in the cluster at `/proxy/<child-id>/` on the same port. Child services listen on separate loopback ports. The proxy supports HTTP, SSE, and WebSocket. [HTTP routes](xspawner/docs/PATH.md)

Build and publish the image with the project version as its tag by passing a repository to the build script:

```bash
bash deploy/build.sh registry.example.com/my-ns/xspawner
```

Pass a second argument to use an explicit tag. To distribute an image that has already been built, use the push and pull scripts:

```bash
# push to a registry, then pull it on the deployment host
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3
./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3

# or let cluster.sh pull it (XSPAWNER_PULL=always pulls on every deploy)
XSPAWNER_IMAGE=registry.example.com/my-ns/xspawner:1.2.3 \
XSPAWNER_PULL=true \
    ./deploy/cluster.sh default 192.168.1.10 8000
```

`push.sh` supports multiple tags, `--all-tags`, and automatic `docker login` via `XSPAWNER_REGISTRY_USER` and `XSPAWNER_REGISTRY_PASSWORD` (or `XSPAWNER_REGISTRY_PASSWORD_FILE`). Registry addresses must be lowercase and namespaced, and pull by digest (`@sha256:...`) is supported.

See [DOCKER.md](DOCKER.md) for the container model, runtime variables, volumes, registry push/pull, backup/update procedures and security notes.

Container deployment is the only supported deployment model; xspawner ships no bare-metal/systemd helper scripts.


## Project Information

- **License**: Apache-2.0
- **Author**: Song Feng
- **Contact**: 43217183@qq.com
- **Repository**: https://github.com/franksongfeng/xspawner


## Summary

XSpawner is a lightweight web management platform for Python developers. Through the combination of "Full Python Stack + Class as a Service + Asynchronous Programming", it lowers the barrier to building asynchronous web services. It is ideal for scenarios requiring rapid development, deployment, and management of small asynchronous web services, especially for developers familiar with Python who want to avoid the complexity of front-end/back-end separation.

