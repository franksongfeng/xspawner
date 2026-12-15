# XSpawner Project

**XSpawner** is a lightweight Python Web Service Cluster for building and managing asynchronous web services. It combines [**Tornado**](https://www.tornadoweb.org/)'s high-performance asynchronous capabilities with [**PyWebIO**](https://pywebio.readthedocs.io)'s rapid UI components, significantly simplifying the development of modern web applications.


## Key Features

XSpawner provides the following key features:

- **Full Python Stack**: Both front-end and back-end are developed in pure Python, with no need to switch languages or frameworks.
- **Class as a Service (CaaS)**: Each service is encapsulated as an independent class, making it easy to organize, reuse, and manage.
- **Simple Lifecycle Management**: Manage service creation, startup, and shutdown through dependency relationships.
- **Proxy Support** lets the root service terminate TLS using a configured certificate and private key, and proxy HTTP, Server-Sent Events (SSE), and WebSocket traffic to registered child services at any depth in the cluster.
- **Asynchronous Programming**: Powered by Tornado's battle-tested coroutines for high-performance asynchronous processing.
- **Database Support**: The storage module uses SQLite through Tortoise ORM. The deployment backup script copies the cluster database and app files to the host.

## Use Cases

- **Internal Management Systems** can be built quickly and directly with XSpawner.
- **Content Management Systems** can use XSpawner as a scaffold.


## Docker Deployment

Container deployment is the only supported deployment model; XSpawner ships no bare-metal/systemd helper scripts. The repository includes one generic Dockerfile for root-service clusters. A XSpawner cluster is one root service plus the multi-level child services it manages, and runs in a single container. The image is built once and reused by every xspawner cluster; the domain/IP, ports and cluster id are passed as runtime environment variables. Docker Compose is not required.

The default build uses Ubuntu 20.04 and Python 3.8. Set `UBUNTU_VERSION=24.04` to build with Ubuntu 24.04 and Python 3.12.


## Project Information

- **License**: Apache-2.0
- **Author**: Song Feng
- **Contact**: 43217183@qq.com
- **Repository**: https://github.com/franksongfeng/xspawner

