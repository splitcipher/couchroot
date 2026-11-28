using Microsoft.DevTunnels.Ssh;
using Microsoft.DevTunnels.Ssh.IO;
using Microsoft.DevTunnels.Ssh.Messages;

[SshMessage("SSH_MSG_CHANNEL_EXTENDED_DATA", MessageNumber)]
internal sealed class ChannelExtendedDataMessage : ChannelMessage
{
    internal const byte MessageNumber = 95;

    public override byte MessageType => MessageNumber;

    public uint DataTypeCode { get; set; }

    public Buffer Data { get; set; }

    protected override void OnRead(ref SshDataReader reader)
    {
        base.OnRead(ref reader);
        DataTypeCode = reader.ReadUInt32();
        Data = reader.ReadBinary();
    }

    protected override void OnWrite(ref SshDataWriter writer)
    {
        base.OnWrite(ref writer);
        writer.Write(DataTypeCode);
        writer.WriteBinary(Data);
    }
}
