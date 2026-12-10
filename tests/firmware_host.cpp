#include "Arduino.h"
#include <cassert>
#include <iostream>
bool setFrequency(uint8_t channel, uint32_t frequencyHz);
#include "../AD9910_Due_Mixed_Ext10MHz/AD9910_Due_Mixed_Ext10MHz.ino"

void command(const std::string &s) {
  Serial.output.clear(); Serial.input=s+"\n"; loop();
}
void tick() {
  timerStatuses={TC_SR_CPCS,0,0}; TC6_Handler(); timerStatuses.clear();
  serviceLocalSweepReports();
}
int main(int argc, char **argv) {
  for(int i=0;i<64;++i) g_APinDescription[i]={&ports[i],1u<<(i%32)};
  setup();
  if(argc>1 && std::string(argv[1])=="--session") {
    std::cout<<Serial.output<<"__END__\n"<<std::flush;
    std::string line;
    while(std::getline(std::cin,line)) {
      Serial.output.clear();
      if(line.find("@TICK ")==0) {
        int n=std::stoi(line.substr(6));
        for(int i=0;i<n && sweepRunning;++i) tick();
      } else command(line);
      std::cout<<Serial.output<<"__END__\n"<<std::flush;
    }
    return 0;
  }
  command("CONFIG 2 IE");
  command("HELLO");
  assert(Serial.output.find("SWEEP_FORMAT=RAW_V1")!=std::string::npos);
  command("F 1 499999999"); assert(channelState[0].frequencyHz==499999999);
  command("F 1 500000000"); assert(Serial.output.find("ERR RANGE")!=std::string::npos);
  command("SWEEP START 1 100000010 110000010 50 3");
  assert(sweepRunning && channelState[0].frequencyHz==100000010);
  tick(); assert(channelState[0].frequencyHz==103333343);
  tick(); tick(); assert(!sweepRunning && channelState[0].frequencyHz==110000010);
  command("SWEEP STATUS");
  assert(Serial.output.find("USER_F=")==std::string::npos);
  command("SWEEP START 1 100000000 110000000 50 3 0 -10");
  assert(!sweepRunning && Serial.output.find("ERR SWEEP")!=std::string::npos);
  assert(channelState[0].frequencyHz==110000010);
  command("SWEEP START 2 499000000 499999999 50 3");
  assert(sweepRunning); tick(); tick(); tick(); assert(channelState[1].frequencyHz==499999999);
  command("SWEEP START 2 110 100 50 3");
  tick(); assert(channelState[1].frequencyHz==107);
  tick(); assert(channelState[1].frequencyHz==104);
  tick(); assert(channelState[1].frequencyHz==100);
  command("SWEEP START 1 505 2010 50 3");
  tick(); assert(channelState[0].frequencyHz==1006);
  tick(); assert(channelState[0].frequencyHz==1508);
  tick(); assert(channelState[0].frequencyHz==2010);
  command("SWEEP START 1 0 500000000 50 3");
  assert(!sweepRunning && Serial.output.find("ERR")!=std::string::npos);
  command("SWEEP START 1 100 110 49 3");
  assert(!sweepRunning && Serial.output.find("ERR")!=std::string::npos);
  command("SWEEP START 1 100 110 50 3"); tick();
  command("SWEEP STOP"); assert(!sweepRunning && channelState[0].frequencyHz==103);
  command("SWEEP START 1 100 110 50 3");
  timerStatuses={TC_SR_CPCS,TC_SR_CPCS}; TC6_Handler();
  assert(!sweepRunning && sweepResult==SWEEP_OVERRUN);
  std::cout<<"PASS: raw endpoints, strict packets, DDA, stop, overrun and unchanged serial limits.\n";
}
