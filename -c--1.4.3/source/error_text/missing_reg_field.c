process missingRegFieldCheck() {
    DsPort.badField = 0;
    DsMacAing.valid = 1;
    update UnknownTable using newEntry at {giHashIdx};
}
