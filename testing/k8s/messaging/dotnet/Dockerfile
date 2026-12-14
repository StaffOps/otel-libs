# .NET messaging probe (specs/messaging-instrumentation MX15, design MQ-D22). Build context: the
# repository root (testing/k8s/build-messagingprobe.sh exports HEAD with git archive);
# Dockerfile.dockerignore next to this file limits it:
#   docker buildx build --platform linux/amd64 \
#     -f testing/k8s/messaging/dotnet/Dockerfile -t otel-libs-mqprobe-dotnet:dev .
# The SDK stage runs on the build machine's platform (portable IL; Confluent.Kafka's librdkafka.redist
# ships the native library for linux-x64 and linux-arm64 under runtimes/, glibc, which the Debian-based
# aspnet image provides). Base images are pinned by digest, as the MongoDB probe and the demo images.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb AS build
WORKDIR /src
COPY dotnet/Directory.Build.props dotnet/Directory.Build.targets dotnet/
COPY dotnet/StaffOps.OtelHelper/StaffOps.OtelHelper.csproj dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Kafka/StaffOps.OtelHelper.Kafka.csproj dotnet/StaffOps.OtelHelper.Kafka/
COPY dotnet/StaffOps.OtelHelper.RabbitMQ/StaffOps.OtelHelper.RabbitMQ.csproj dotnet/StaffOps.OtelHelper.RabbitMQ/
COPY testing/k8s/messaging/dotnet/MessagingProbe.csproj testing/k8s/messaging/dotnet/
RUN dotnet restore testing/k8s/messaging/dotnet/MessagingProbe.csproj
COPY dotnet/StaffOps.OtelHelper/ dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Kafka/ dotnet/StaffOps.OtelHelper.Kafka/
COPY dotnet/StaffOps.OtelHelper.RabbitMQ/ dotnet/StaffOps.OtelHelper.RabbitMQ/
COPY testing/k8s/messaging/dotnet/ testing/k8s/messaging/dotnet/
RUN dotnet publish testing/k8s/messaging/dotnet/MessagingProbe.csproj -c Release --no-restore -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0@sha256:bfd912c83295ce66d4b706ebb8541b9f14259b0e76fbb88b2751f58ce2399d2e
WORKDIR /app
COPY --from=build /app .
USER $APP_UID
ENTRYPOINT ["dotnet", "MessagingProbe.dll"]
