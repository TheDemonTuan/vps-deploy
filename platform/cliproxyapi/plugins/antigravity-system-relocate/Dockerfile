# Tests and builds the plugin on its node (roles/cliproxyapi), for the node's architecture and the
# glibc of the CLIProxyAPI image (Debian bookworm): docker build --output type=local,dest=<dir> .
FROM golang:1.27.5-bookworm@sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN go vet ./... && go test ./... \
 && go build -trimpath -buildmode=c-shared -ldflags=-s -o /out/antigravity-system-relocate.so .

FROM scratch
COPY --from=build /out/antigravity-system-relocate.so /
