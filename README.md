# XSpawner Project

**XSpawner** is a lightweight Python Web Service Cluster for building and managing asynchronous web services. It combines [**Tornado**](https://www.tornadoweb.org/)'s high-performance asynchronous capabilities with [**PyWebIO**](https://pywebio.readthedocs.io)'s rapid UI components, significantly simplifying the development of modern web applications.

[中文指南](Guide.md)

## Key Features

- **Full Python Stack** — Build both the front end and back end in pure Python.
- **Class as a Service (CaaS)** — Define each service as an independent class so you can organize, reuse, and manage it separately.
- **Simple Lifecycle Management** — Manage service creation, startup, and shutdown based on service dependencies.
- **Proxy Support** — Every `Manager`, including the root service, can forward HTTP, Server-Sent Events (SSE), and WebSocket traffic to registered descendants in its own service tree. The root service can terminate TLS using a configured certificate and private key.
- **Asynchronous Programming** — Use Tornado coroutines for high-performance asynchronous processing.
- **Database Support** — Store data in SQLite through Tortoise ORM. Use the deployment backup script to copy the cluster database and app files to the host.

## Use Cases

- **Internal Management Systems** can be built quickly and directly with XSpawner.
- **Content Management Systems** can use XSpawner as a scaffold.


## Docker Deployment

Container deployment is the only supported deployment model. Each XSpawner cluster runs in one Docker container, where systemd manages the root service and its child services at every level. All clusters can reuse the same image and receive their cluster ID, host name or IP address, and root port at runtime. The deployment scripts use `docker build` and `docker run`.

The default build uses Ubuntu 24.04 and Python 3.12. Set `UBUNTU_VERSION=20.04` to build with Ubuntu 20.04 and Python 3.8.

See the [Docker deployment guide](DOCKER.md) and [HTTP route reference](xspawner/docs/PATH.md).

## Project Information

- **License**: Apache-2.0
- **Author**: Song Feng
- **Contact**: 43217183@qq.com
- **Repository**: https://github.com/franksongfeng/xspawner

