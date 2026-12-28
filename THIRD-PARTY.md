# 第三方组件

| 组件 | 位置 | 许可 |
|---|---|---|
| [noVNC](https://github.com/novnc/noVNC) 1.7.0，未修改 | `app/ui/novnc` | MPL-2.0，见 `app/ui/novnc/LICENSE.txt` |
| [pako](https://github.com/nodeca/pako)，随 noVNC 附带 | `app/ui/novnc/vendor/pako` | MIT，见该目录的 `LICENSE` |
| [guacamole-common-js](https://guacamole.apache.org/) 1.5.0，未修改 | `app/ui/guac` | Apache-2.0，见 `app/ui/guac/LICENSE.txt` |

安装包里的 `guacd.tar.gz` 是内置网页远程桌面的连接组件，由 `tools/make-guacd.sh` 从官方镜像 `guacamole/guacd:1.6.0` 原样取出，包含 guacd（Apache-2.0）、FreeRDP（Apache-2.0）和它们依赖的库。完整清单、许可和源码地址见 `app/guacd-licenses`。

Apache Guacamole  
Copyright The Apache Software Foundation  
This product includes software developed at The Apache Software Foundation (http://www.apache.org/).
