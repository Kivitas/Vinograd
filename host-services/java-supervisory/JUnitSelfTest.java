import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/** JUnit 5 checks for the Java supervisory classes; mirrors SelfTest.java. */
class JUnitSelfTest {
    @Test void headerMatchesFieldCount() {
        assertEquals(Fields.FIELD_COUNT, Fields.HEADER.split(",", -1).length);
    }

    @Test void floatBoundsAligned() {
        assertEquals(Fields.FLOAT_BOUND_NAMES.length, Fields.FLOAT_BOUNDS.length);
        assertEquals(Fields.INT_BOUND_NAMES.length, Fields.INT_BOUNDS.length);
    }

    @Test void columnIndexesMatchHeader() {
        String[] cols = Fields.HEADER.split(",", -1);
        assertEquals("lat_deg", cols[Fields.LAT_DEG]);
        assertEquals("timestamp_us", cols[Fields.TIMESTAMP_US]);
        assertEquals("sys_state", cols[Fields.SYS_STATE]);
    }

    @Test void rbacDeniesByDefault() {
        assertTrue(Rbac.allowed(Rbac.Role.VIEWER, Rbac.Action.READ_TELEMETRY));
        assertFalse(Rbac.allowed(Rbac.Role.VIEWER, Rbac.Action.INJECT_FAULT));
        assertTrue(Rbac.allowed(Rbac.Role.ADMIN, Rbac.Action.ADMINISTER));
        assertThrows(SecurityException.class,
            () -> Rbac.require(Rbac.Role.VIEWER, Rbac.Action.INJECT_FAULT));
    }

    @Test void authorityNeedsSwitchPermissionAndHealth() {
        assertEquals(Authority.Decision.DENY,
            Authority.evaluate(false, true, false, true, 3.0, 12.0, 10.0, 2000.0));
        assertEquals(Authority.Decision.DENY,
            Authority.evaluate(true, false, false, true, 3.0, 12.0, 10.0, 2000.0));
        assertEquals(Authority.Decision.ARM,
            Authority.evaluate(true, true, false, true, 3.0, 12.0, 10.0, 2000.0));
    }

    @Test void authorityAbortsOverGAndGeofence() {
        assertEquals(Authority.Decision.ABORT,
            Authority.evaluate(true, true, false, true, 13.0, 12.0, 10.0, 2000.0));
        assertEquals(Authority.Decision.ABORT,
            Authority.evaluate(true, true, false, true, 3.0, 12.0, 5000.0, 2000.0));
        assertEquals(Authority.Decision.ABORT,
            Authority.evaluate(false, false, false, false, Double.NaN, 12.0, 10.0, 2000.0));
    }
}
