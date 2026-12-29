ARG BASE=debian:bookworm-slim
FROM ${BASE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 openssh-server openssh-client openssl sudo qrencode curl ca-certificates && mkdir -p /run/sshd
