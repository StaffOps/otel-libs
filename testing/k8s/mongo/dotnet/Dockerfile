# .NET MongoDB probe (specs/mongodb-instrumentation MT7 / MT9e, design MG-D8). Build context: the
# repository root (testing/k8s/build-mongoprobe.sh exports HEAD with git archive);
# Dockerfile.dockerignore next to this file limits it. The driver version is a build argument
# (default 3.14.1, inside StaffOps.OtelHelper.Mongo's range [3.9.0,4.0.0)):
#   docker buildx build --platform linux/amd64 --build-arg MONGODRIVER_VERSION=3.14.1 \
#     -f testing/k8s/mongo/dotnet/Dockerfile -t otel-libs-mongoprobe-dotnet:dev .
# The SDK stage runs on the build machine's platform (portable IL); base images are pinned by
# digest, as the demo images.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb AS build
ARG MONGODRIVER_VERSION=3.14.1
WORKDIR /src
COPY dotnet/Directory.Build.props dotnet/Directory.Build.targets dotnet/
COPY dotnet/StaffOps.OtelHelper/StaffOps.OtelHelper.csproj dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Mongo/StaffOps.OtelHelper.Mongo.csproj dotnet/StaffOps.OtelHelper.Mongo/
COPY testing/k8s/mongo/dotnet/MongoProbe.csproj testing/k8s/mongo/dotnet/
RUN dotnet restore testing/k8s/mongo/dotnet/MongoProbe.csproj -p:MongoDriverVersion=$MONGODRIVER_VERSION
COPY dotnet/StaffOps.OtelHelper/ dotnet/StaffOps.OtelHelper/
COPY dotnet/StaffOps.OtelHelper.Mongo/ dotnet/StaffOps.OtelHelper.Mongo/
COPY testing/k8s/mongo/dotnet/ testing/k8s/mongo/dotnet/
RUN dotnet publish testing/k8s/mongo/dotnet/MongoProbe.csproj -c Release --no-restore \
      -p:MongoDriverVersion=$MONGODRIVER_VERSION -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0@sha256:bfd912c83295ce66d4b706ebb8541b9f14259b0e76fbb88b2751f58ce2399d2e
WORKDIR /app
COPY --from=build /app .
USER $APP_UID
ENTRYPOINT ["dotnet", "MongoProbe.dll"]
