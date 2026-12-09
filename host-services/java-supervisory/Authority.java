/**
 * Authority.java - independent flight-authority interlock (Java opinion).
 *
 * The C++ flight computer, the C actuator HAL and this class each decide
 * independently whether motion is permitted. Disagreement means a bug in
 * one of them; agreement is not proof of flightworthiness.
 *
 * Rules, deliberately the same as guidance.cpp / actuators.h:
 *   - arming needs scenario permission AND the physical switch AND health;
 *   - any abort request wins over everything;
 *   - over-g and geofence breach force ABORT.
 */
public final class Authority {
    private Authority() {}

    public enum Decision { DENY, HOLD, ARM, ABORT }

    public static Decision evaluate(boolean armSwitch, boolean scenarioPermits,
                                    boolean abortPressed, boolean healthNominal,
                                    double gLoad, double maxG,
                                    double distanceFromPadM, double geofenceM) {
        if (abortPressed) return Decision.ABORT;
        if (!Double.isFinite(gLoad) || !Double.isFinite(distanceFromPadM)) return Decision.ABORT;
        if (gLoad > maxG) return Decision.ABORT;
        if (distanceFromPadM > geofenceM) return Decision.ABORT;
        if (!healthNominal) return Decision.DENY;
        if (!scenarioPermits) return Decision.DENY;
        if (!armSwitch) return Decision.DENY;
        return Decision.ARM;
    }

    /** Motion is only allowed while the decision is ARM. */
    public static boolean permitsMotion(Decision d) {
        return d == Decision.ARM;
    }
}
