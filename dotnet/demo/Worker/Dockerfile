# demo-dotnet-worker (specs/demo-environment, task DE3d). Build context: the
# repository root, so the shared contract under demo/ is visible (DE-D3):
#   docker build --platform linux/amd64 -t otel-libs-demo-dotnet-worker:dev -f dotnet/demo/Worker/Dockerfile .
# Dockerfile.dockerignore next to this file limits the context to what the
# build needs. The helper comes in by project reference (no package feed).
# The SDK stage runs on the build machine's platform: the output is portable IL
# (framework-dependent, no runtime identifier), so the linux/amd64 runtime
# stage runs it and protoc (Grpc.Tools) never runs under emulation. Base
# images are pinned by digest (multi-arch index of the 10.0 tag, 2026-11-16).
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb AS build
WORKDIR /src
# Project files first: the restore layer is reused while only sources change.
COPY dotnet/Directory.Build.props dotnet/Directory.Build.targets dotnet/
COPY dotnet/StaffOps.OtelHelper/StaffOps.OtelHelper.csproj dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Redis/StaffOps.OtelHelper.Redis.csproj dotnet/StaffOps.OtelHelper.Redis/
COPY dotnet/StaffOps.OtelHelper.Kafka/StaffOps.OtelHelper.Kafka.csproj dotnet/StaffOps.OtelHelper.Kafka/
COPY dotnet/StaffOps.OtelHelper.RabbitMQ/StaffOps.OtelHelper.RabbitMQ.csproj dotnet/StaffOps.OtelHelper.RabbitMQ/
COPY dotnet/demo/Directory.Build.props dotnet/demo/
COPY dotnet/demo/Common/Demo.Common.csproj dotnet/demo/Common/packages.lock.json dotnet/demo/Common/
COPY dotnet/demo/Messaging/Demo.Messaging.csproj dotnet/demo/Messaging/packages.lock.json dotnet/demo/Messaging/
COPY dotnet/demo/Worker/Demo.Worker.csproj dotnet/demo/Worker/packages.lock.json dotnet/demo/Worker/
RUN dotnet restore dotnet/demo/Worker/Demo.Worker.csproj
COPY demo/proto/ demo/proto/

COPY dotnet/StaffOps.OtelHelper/ dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Redis/ dotnet/StaffOps.OtelHelper.Redis/
COPY dotnet/StaffOps.OtelHelper.Kafka/ dotnet/StaffOps.OtelHelper.Kafka/
COPY dotnet/StaffOps.OtelHelper.RabbitMQ/ dotnet/StaffOps.OtelHelper.RabbitMQ/
COPY dotnet/demo/Common/ dotnet/demo/Common/
COPY dotnet/demo/Messaging/ dotnet/demo/Messaging/
COPY dotnet/demo/Worker/ dotnet/demo/Worker/
RUN dotnet publish dotnet/demo/Worker/Demo.Worker.csproj -c Release --no-restore -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0@sha256:bfd912c83295ce66d4b706ebb8541b9f14259b0e76fbb88b2751f58ce2399d2e
WORKDIR /app
COPY --from=build /app .
# Non-root: the image's numeric app user (runAsNonRoot can verify it).
USER $APP_UID
ENTRYPOINT ["dotnet", "Demo.Worker.dll"]
