process unsupportedCheck() {
    DsPort.aft = 1;
    update DsMacLrn using newDsMacEntry at {giHashIdx, giLrnSubIdx};
    Enqueue PacketByte with updated header waiting for outgoing;
    foo_unknown_statement abc def;
}

