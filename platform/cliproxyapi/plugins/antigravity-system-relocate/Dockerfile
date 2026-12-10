# Tests and builds the plugin on its node (roles/cliproxyapi), for the node's architecture and the
# glibc of the CLIProxyAPI image (Debian bookworm): docker build --output type=local,dest=<dir> .
FROM golang:1.26.12-bookworm@sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN go vet ./... && go test ./... \
 && go build -trimpath -buildmode=c-shared -ldflags=-s -o /out/antigravity-system-relocate.so .

FROM scratch
COPY --from=build /out/antigravity-system-relocate.so /
