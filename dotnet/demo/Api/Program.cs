// demo-dotnet-api (specs/demo-environment, task DE3d): POST /orders, the gRPC
// client of demo.v1.OrderService, the Redis cache client and the queue producer,
// and the Kafka producer and RabbitMQ publisher of the messaging leg (MQ-D25, MX19).
// Every setting comes from the environment (DR0; DE-D13 r3.3):
//   DEMO_HTTP_PORT (8080), DEMO_BACKEND_ADDR (demo-dotnet-backend:50051),
//   DEMO_REDIS_ADDR (demo-redis:6379), DEMO_REDIS_PASSWORD_FILE (required, read once),
//   DEMO_KAFKA_BOOTSTRAP (demo-kafka:9092), DEMO_RABBITMQ_HOST (demo-rabbitmq),
//   DEMO_RABBITMQ_PORT_AMQP (5672), DEMO_RABBITMQ_USER (demo),
//   DEMO_RABBITMQ_PASSWORD_FILE (required, read once).
using StackExchange.Redis;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelHelper.RabbitMQ;
using StaffOps.OtelHelper.Redis;
using StaffOps.OtelLibs.Demo;
using StaffOps.OtelLibs.Demo.Api;
using StaffOps.OtelLibs.Demo.Messaging;
using StaffOps.OtelLibs.Demo.V1;

var builder = WebApplication.CreateBuilder(args);
// The helper's exporter (or its stdout fallback) is the only log output.
builder.Logging.ClearProviders();
// Stop budget (MQ-D25 item 5): the server and the clients within DemoHosting.ServerShutdownTimeout (8 s),
// then the telemetry flush within DemoHosting.FlushTimeout (5 s), below the pod's 15 s grace.
builder.Services.Configure<HostOptions>(o => o.ShutdownTimeout = DemoHosting.ServerShutdownTimeout);

var httpPort = DemoSettings.Port("DEMO_HTTP_PORT", 8080);
builder.WebHost.ConfigureKestrel(kestrel => kestrel.ListenAnyIP(httpPort));

builder.Services.AddDemoTelemetry();
builder.Services.AddSingleton(_ => DemoRedis.ConnectFromEnvironment());
// Instruments the multiplexer registered above (resolved when the tracer provider is built).
builder.Services.AddOtelHelperRedis();

var backendUri = DemoSettings.BackendUri(DemoSettings.Get("DEMO_BACKEND_ADDR", "demo-dotnet-backend:50051"));
builder.Services.AddSingleton(_ => Grpc.Net.Client.GrpcChannel.ForAddress(backendUri));
builder.Services.AddSingleton(sp => new OrderService.OrderServiceClient(sp.GetRequiredService<Grpc.Net.Client.GrpcChannel>()));
// Kafka and RabbitMQ (MQ-D25): the helper's spans and metrics; the clients, the declaration loops and
// the stop steps in one hosted service, which starts before the server listens and stops after it.
builder.Services.AddOtelHelperKafka();
builder.Services.AddOtelHelperRabbitMQ();
var messagingSettings = MessagingSettings.FromEnvironment();
builder.Services.AddSingleton(sp => ApiMessaging.Create(messagingSettings, sp.GetRequiredService<ILoggerFactory>()));
builder.Services.AddSingleton(sp => sp.GetRequiredService<ApiMessagingClients>().Host);
builder.Services.AddSingleton(sp => sp.GetRequiredService<ApiMessagingClients>().Orders);
builder.Services.AddHostedService(sp => sp.GetRequiredService<ApiMessaging>());

builder.Services.AddSingleton(sp => new ApiHealth(sp.GetRequiredService<IConnectionMultiplexer>(),
    new Grpc.Health.V1.Health.HealthClient(sp.GetRequiredService<Grpc.Net.Client.GrpcChannel>()),
    messagingReady: () => sp.GetRequiredService<ApiMessaging>().Ready));

var (redisHost, redisPort) = DemoRedis.ServerOf(DemoSettings.Get("DEMO_REDIS_ADDR", "demo-redis:6379"));
builder.Services.AddSingleton(new OrderEndpoint.Settings(DemoSettings.CurrentRunId(), redisHost, redisPort));
builder.Services.AddSingleton<OrderEndpoint>();

var app = builder.Build();
// After the hosted services stopped (clients closed), before the container is disposed.
app.Lifetime.ApplicationStopped.Register(() => DemoHosting.FlushAtExit(app.Services));
app.MapPost("/orders", (OrderRequest? order, OrderEndpoint endpoint, CancellationToken cancellationToken) =>
    endpoint.HandleAsync(order, cancellationToken));
// Probe paths: excluded from traces by the helper's health-path filter (design D5).
// GET /health (DE-D7 r3.4, DE-D11 r3.6): 200 only when Redis is connected, the backend answers
// SERVING and both broker topologies were declared once (MQ-D25 item 2, latched); the worker waits for
// it before its first order. The only probe path, as in the other
// languages (DE19 (c)): liveness is the pod's TCP check.
app.MapGet("/health", Ready);
app.Run();

static async Task<IResult> Ready(ApiHealth health, CancellationToken cancellationToken) =>
    await health.IsReadyAsync(cancellationToken) ? Results.Ok("ok") : Results.StatusCode(StatusCodes.Status503ServiceUnavailable);
