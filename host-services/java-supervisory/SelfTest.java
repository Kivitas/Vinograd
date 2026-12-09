/**
 * In-JVM self tests for the generated schema binding and RBAC matrix.
 * Runs without JUnit so the build needs no network fetch.
 */
public final class SelfTest {
    private SelfTest() {}

    private static void check(boolean cond, String name, java.util.List<String> failures) {
        if (!cond) failures.add(name);
    }

    public static int run() {
        java.util.List<String> failures = new java.util.ArrayList<>();
        check(Fields.FIELD_COUNT == Fields.HEADER.split(",", -1).length,
              "header_matches_field_count", failures);
        check(Fields.FLOAT_BOUND_NAMES.length == Fields.FLOAT_BOUNDS.length,
              "float_bounds_aligned", failures);
        check(Fields.INT_BOUND_NAMES.length == Fields.INT_BOUNDS.length,
              "int_bounds_aligned", failures);
        String[] cols = Fields.HEADER.split(",", -1);
        check(cols[Fields.LAT_DEG].equals("lat_deg"), "lat_deg_index", failures);
        check(cols[Fields.TIMESTAMP_US].equals("timestamp_us"), "timestamp_index", failures);
        check(cols[Fields.SYS_STATE].equals("sys_state"), "sys_state_index", failures);
        check(Rbac.allowed(Rbac.Role.VIEWER, Rbac.Action.READ_TELEMETRY),
              "viewer_can_read", failures);
        check(!Rbac.allowed(Rbac.Role.VIEWER, Rbac.Action.INJECT_FAULT),
              "viewer_cannot_inject", failures);
        check(!Rbac.allowed(Rbac.Role.ANALYST, Rbac.Action.CHANGE_CONFIG),
              "analyst_cannot_change_config", failures);
        check(Rbac.allowed(Rbac.Role.ADMIN, Rbac.Action.ADMINISTER),
              "admin_can_administer", failures);
        boolean threw = false;
        try {
            Rbac.require(Rbac.Role.VIEWER, Rbac.Action.INJECT_FAULT);
        } catch (SecurityException e) {
            threw = true;
        }
        check(threw, "rbac_denies_by_default", failures);

        check(Authority.evaluate(false, true, false, true, 3.0, 12.0, 10.0, 2000.0)
              == Authority.Decision.DENY, "authority_needs_switch", failures);
        check(Authority.evaluate(true, false, false, true, 3.0, 12.0, 10.0, 2000.0)
              == Authority.Decision.DENY, "authority_needs_permission", failures);
        check(Authority.evaluate(true, true, false, true, 3.0, 12.0, 10.0, 2000.0)
              == Authority.Decision.ARM, "authority_arms_when_all_ok", failures);
        check(Authority.evaluate(true, true, false, true, 13.0, 12.0, 10.0, 2000.0)
              == Authority.Decision.ABORT, "authority_aborts_over_g", failures);
        check(Authority.evaluate(true, true, false, true, 3.0, 12.0, 5000.0, 2000.0)
              == Authority.Decision.ABORT, "authority_aborts_geofence", failures);
        check(!Authority.permitsMotion(Authority.Decision.HOLD), "authority_denies_motion", failures);

        if (failures.isEmpty()) {
            System.out.println("{\"command\":\"java-selftest\",\"ok\":true,\"checks\":16}");
            return 0;
        }
        System.out.println("{\"command\":\"java-selftest\",\"ok\":false,\"failures\":"
            + failures + "}");
        return 3;
    }
}
