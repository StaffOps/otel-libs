using System.Net.Sockets;

namespace StaffOps.OtelHelper.Tests;

/// <summary>Shared helpers for tests that bind local listeners.</summary>
internal static class TestPorts
{
    /// <summary>
    /// The ports <see cref="FreeTcpPort"/> gives: below the ephemeral range (Linux 32768–60999, macOS
    /// 49152–65535), from which the system takes the local port of any outgoing connection,
    /// possibly between the check and the caller's bind.
    /// </summary>
    private const int FirstPort = 15000;

    private const int LastPort = 32000;

    private static int nextPort = Random.Shared.Next(LastPort - FirstPort);

    /// <summary>A TCP port nothing listens on, on any interface. Same code in <c>CaseKinds</c> of the parity driver.</summary>
    internal static int FreeTcpPort()
    {
        // TcpListener.Create listens on every interface, IPv4 and IPv6. A random start keeps
        // processes that run at the same time apart; a port is not given twice in one process.
        for (var attempt = 0; attempt < LastPort - FirstPort; attempt++)
        {
            var port = FirstPort + (int)((uint)Interlocked.Increment(ref nextPort) % (LastPort - FirstPort));
            try
            {
                var listener = TcpListener.Create(port);
                listener.Start();
                listener.Stop();
                return port;
            }
            catch (SocketException)
            {
                // In use: the next one.
            }
        }

        throw new InvalidOperationException($"no free TCP port from {FirstPort} to {LastPort - 1}");
    }
}
