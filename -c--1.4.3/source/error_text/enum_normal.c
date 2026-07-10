// Test: normal enum with trailing comma
enum Workday {
    saturday,
    sunday = 0,
    monday,
    tuesday,
};

process enumTest() {
    x = sunday;
}
