package main

import (
	"bytes"
	"testing"
)

func FuzzAggregate(f *testing.F) {
	header := "timestamp_us,seq,lat_deg,lon_deg,alt_m,vel_n_mps,vel_e_mps,vel_d_mps,ax_mps2,ay_mps2,az_mps2,roll_deg,pitch_deg,yaw_deg,p,q,r,thrust_n,faults\n"
	f.Add([]byte(header + "1,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0\n"))
	f.Fuzz(func(t *testing.T, data []byte) {
		_, _ = aggregateReader(bytes.NewReader(data))
	})
}
