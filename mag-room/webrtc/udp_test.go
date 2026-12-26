package main

import (
	"bytes"
	"flag"
	"fmt"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/pion/webrtc/v4"
)

func TestAuthenticatedDatagram(t *testing.T) {
	key := []byte("a-test-authentication-secret-123456")
	in := []byte(`{"kind":"pointer","x":240,"y":72}`)
	data := encode(key, 3, 19, in)
	p, err := authenticate(data, key)
	if err != nil || p.kind != 3 || p.seq != 19 || p.index != 0 || p.total != 1 || !bytes.Equal(p.body, in) {
		t.Fatalf("round trip: %+v %v", p, err)
	}
	data[9] ^= 0xff
	if _, err := authenticate(data, key); err == nil {
		t.Fatal("tampered packet accepted")
	}
	data = encode(key, 3, 19, in)
	if _, err := authenticate(data, []byte("wrong-secret-xxxxxxxxxxxxxxxxxx")); err == nil {
		t.Fatal("wrong HMAC key accepted")
	}
}
func TestKeyOfARemovedVMIsForgotten(t *testing.T) {
	state := t.TempDir()
	t.Setenv("MAG_ROOM_STATE", state)
	write := func(vm, key string) {
		if err := os.MkdirAll(state+"/browser-udp-keys", 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(keyFile(vm), []byte(key), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	first, second := strings.Repeat("a", 64), strings.Repeat("b", 64)
	write("agent1", first)
	write("agent2", first)
	r := &relay{bots: make(map[string]*bot), addresses: make(map[string]string)}
	var conns []*webrtc.PeerConnection
	for i, vm := range []string{"agent1", "agent2"} {
		if _, ok := r.key(vm); !ok {
			t.Fatal("key not read")
		}
		pc, err := webrtc.NewPeerConnection(webrtc.Configuration{})
		if err != nil {
			t.Fatal(err)
		}
		defer pc.Close()
		conns = append(conns, pc)
		addr := &net.UDPAddr{IP: net.IPv4(192, 168, 122, byte(10+i))}
		r.bots[vm] = &bot{vm: vm, addr: addr, peers: map[*peer]struct{}{{conn: pc}: {}}}
		r.addresses[addr.IP.String()] = vm
	}
	if err := os.Remove(keyFile("agent1")); err != nil {
		t.Fatal(err)
	}
	r.checkKeys()
	if _, ok := r.key("agent1"); ok || r.bots["agent1"] != nil || len(r.addresses) != 1 {
		t.Fatal("the removed VM is still known")
	}
	if conns[0].ConnectionState() != webrtc.PeerConnectionStateClosed || conns[1].ConnectionState() == webrtc.PeerConnectionStateClosed {
		t.Fatal("exactly the viewers of the removed VM are disconnected")
	}
	if r.bots["agent2"] == nil {
		t.Fatal("the other VM was touched")
	}
	write("agent2", second)
	r.checkKeys()
	if key, ok := r.key("agent2"); !ok || string(key) != second {
		t.Fatal("a VM made anew needs its new key")
	}
}
func TestTailnetIPv4(t *testing.T) {
	if !tailnetIPv4(net.ParseIP("100.64.0.1")) || !tailnetIPv4(net.ParseIP("100.127.255.255")) || !tailnetIPv4(net.ParseIP("100.123.114.16")) {
		t.Fatal("tailnet range")
	}
	for _, s := range []string{"100.63.255.255", "100.128.0.1", "192.168.0.65", "10.0.0.1", ""} {
		if tailnetIPv4(net.ParseIP(s)) {
			t.Fatal(s)
		}
	}
}

func TestTailnetAddressIsAdvertisedWithoutReplacingHost(t *testing.T) {
	setting := webrtc.SettingEngine{}
	setting.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	if err := setting.SetEphemeralUDPPortRange(18840, 18890); err != nil {
		t.Fatal(err)
	}
	setting.SetNAT1To1IPs([]string{"100.64.0.8"}, webrtc.ICECandidateTypeSrflx)
	pc, err := webrtc.NewAPI(webrtc.WithSettingEngine(setting)).NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	defer pc.Close()
	if _, err := pc.CreateDataChannel("control", nil); err != nil {
		t.Fatal(err)
	}
	offer, err := pc.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := pc.SetLocalDescription(offer); err != nil {
		t.Fatal(err)
	}
	<-webrtc.GatheringCompletePromise(pc)
	sdp := pc.LocalDescription().SDP
	if !strings.Contains(sdp, "100.64.0.8") || !strings.Contains(sdp, "typ srflx") {
		t.Fatalf("tailnet candidate missing:\n%s", sdp)
	}
	if !strings.Contains(sdp, "typ host") {
		t.Fatalf("LAN host candidate was replaced:\n%s", sdp)
	}
}

func TestMalformedDatagram(t *testing.T) {
	key := []byte("test-hmac-xxxxxxxxxxxxxxxxxxxxxxx")
	for _, s := range [][]byte{{}, []byte("MGB1"), make([]byte, 1500)} {
		if _, err := authenticate(s, key); err == nil {
			t.Fatal("malformed packet accepted")
		}
	}
}

// mag-test-timeout: 60
func TestMain(m *testing.M) {
	flag.Parse()
	raw := flag.Lookup("test.timeout").Value.String()
	d, err := time.ParseDuration(raw)
	if err != nil || d <= 0 || d > 2*time.Minute {
		fmt.Fprintf(os.Stderr, "go test -timeout must be set and at most 2m, got %q\n", raw)
		os.Exit(1)
	}
	os.Exit(m.Run())
}
