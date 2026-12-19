# .NET MySQL probe (specs/semconv-v1.45 SM11, design SV-D9). Build context: the
# repository root (testing/k8s/build-mysqlprobe.sh exports HEAD with git
# archive); Dockerfile.dockerignore next to this file limits it. One image per
# MySqlConnector line:
#   docker buildx build --platform linux/amd64 --build-arg MYSQLCONNECTOR_VERSION=2.6.2 \
#     -f testing/k8s/mysql/dotnet/Dockerfile -t otel-libs-mysqlprobe-dotnet26:dev .
#   docker buildx build --platform linux/amd64 --build-arg MYSQLCONNECTOR_VERSION=3.0.0 \
#     -f testing/k8s/mysql/dotnet/Dockerfile -t otel-libs-mysqlprobe-dotnet30:dev .
# The SDK stage runs on the build machine's platform (portable IL); base images
# are pinned by digest, as the demo images.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb AS build
ARG MYSQLCONNECTOR_VERSION=2.6.2
WORKDIR /src
COPY dotnet/Directory.Build.props dotnet/Directory.Build.targets dotnet/
COPY dotnet/StaffOps.OtelHelper/StaffOps.OtelHelper.csproj dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Sql/StaffOps.OtelHelper.Sql.csproj dotnet/StaffOps.OtelHelper.Sql/
COPY testing/k8s/mysql/dotnet/MysqlProbe.csproj testing/k8s/mysql/dotnet/
RUN dotnet restore testing/k8s/mysql/dotnet/MysqlProbe.csproj -p:MySqlConnectorVersion=$MYSQLCONNECTOR_VERSION
COPY dotnet/StaffOps.OtelHelper/ dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Sql/ dotnet/StaffOps.OtelHelper.Sql/
COPY testing/k8s/mysql/dotnet/ testing/k8s/mysql/dotnet/
RUN dotnet publish testing/k8s/mysql/dotnet/MysqlProbe.csproj -c Release --no-restore \
      -p:MySqlConnectorVersion=$MYSQLCONNECTOR_VERSION -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0@sha256:bfd912c83295ce66d4b706ebb8541b9f14259b0e76fbb88b2751f58ce2399d2e
WORKDIR /app
COPY --from=build /app .
USER $APP_UID
ENTRYPOINT ["dotnet", "MysqlProbe.dll"]
