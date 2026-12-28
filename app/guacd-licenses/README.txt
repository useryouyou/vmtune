guacd.tar.gz contains unmodified binaries from the official Docker image
guacamole/guacd:1.6.0 (sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f),
which is based on Alpine Linux 3.18. Only the RDP parts and the libraries they need are included.

Component                    Version     License (text in this folder)
Apache Guacamole server      1.6.0       Apache-2.0      guacamole-server-LICENSE.txt, -NOTICE.txt
FreeRDP, WinPR               2.11.7      Apache-2.0      FreeRDP.txt
OpenSSL                      1.1.1u      OpenSSL/SSLeay  openssl.txt
musl                         1.2.4       MIT             musl.txt
cairo                        1.17.8      MPL-1.1 (used here) or LGPL-2.1   libcairo2.txt
pixman                       0.42.2      MIT             libpixman-1-0.txt
FreeType                     2.13.0      FTL             libfreetype6.txt
fontconfig                   2.14.2      MIT             libfontconfig1.txt
libX11 1.8.7, libxcb 1.15, libXau 1.0.11, libXdmcp 1.1.4, libXext 1.3.5, libXrender 0.9.11
                                         MIT             libx11-6.txt, libxcb1.txt, libxau6.txt, ...
libwebp                      1.3.2       BSD-3-Clause    libwebp7.txt
libjpeg-turbo                2.1.5.1     IJG, BSD, zlib  libjpeg62-turbo.txt
libpng                       1.6.44      libpng          libpng16-16.txt
zlib                         1.2.13      zlib            zlib1g.txt
bzip2                        1.0.8       bzip2           libbz2-1.0.txt
brotli                       1.0.9       MIT             libbrotli1.txt
expat                        2.7.0       MIT             libexpat1.txt
libbsd 0.11.7, libmd 1.0.4               BSD and others  libbsd0.txt, libmd0.txt
libuuid (util-linux)         2.38.1      BSD-3-Clause    libuuid1.txt
libssh2                                  BSD-3-Clause    libssh2-1.txt

The lib*.txt and zlib1g.txt files are the copyright files Debian ships for the same projects.

Source code: https://github.com/apache/guacamole-server (its Dockerfile builds FreeRDP and libssh2)
and https://gitlab.alpinelinux.org/alpine/aports, branch 3.18-stable (all other libraries,
including the source location and patches of cairo).

This software is based in part on the work of the FreeType Team and the Independent JPEG Group.