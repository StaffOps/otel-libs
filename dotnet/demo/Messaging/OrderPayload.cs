using System.Text;
using System.Text.Json;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The body of a Kafka or RabbitMQ order message: <c>{"order_id":…,"scenario":…}</c> (the fields of
/// the Redis queue event, DE-D6). The context travels in headers, never in the body.
/// </summary>
public static class OrderPayload
{
    /// <summary>The JSON text of one message.</summary>
    public static string Encode(string orderId, string scenario) =>
        JsonSerializer.Serialize(new Dictionary<string, string> { ["order_id"] = orderId, ["scenario"] = scenario });

    /// <summary>The UTF-8 bytes of <see cref="Encode"/>.</summary>
    public static byte[] EncodeBytes(string orderId, string scenario) => Encoding.UTF8.GetBytes(Encode(orderId, scenario));

    /// <summary>The order id of a message body; null when the body is not such a message.</summary>
    public static string? OrderId(ReadOnlySpan<byte> body)
    {
        try
        {
            using var document = JsonDocument.Parse(body.ToArray());
            return document.RootElement.ValueKind == JsonValueKind.Object
                && document.RootElement.TryGetProperty("order_id", out var id) && id.ValueKind == JsonValueKind.String
                ? id.GetString()
                : null;
        }
        catch (Exception ex) when (ex is JsonException or ArgumentException)
        {
            return null;
        }
    }

    /// <summary>The order id of a message text; null when it is not such a message.</summary>
    public static string? OrderId(string? text) => text is null ? null : OrderId(Encoding.UTF8.GetBytes(text));
}
