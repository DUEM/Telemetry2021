#ifndef SD_HEADER
#define SD_HEADER

struct conf {
    unsigned int gps_update;
    unsigned int sd_update;
    unsigned int status_update;
    unsigned int mppt_update;
    long time_fix;
    int serialCanMsg;
    int gps_nmea_log;  // 1: record the raw GPS NMEA stream in YYMMDDNN.gps (default), 0: don't
    double value0; 
    double value1;
};

void setupSD();
void startSDLog();
void logNMEAChar(char c); // buffer one raw GPS byte for the NMEA log
void flushSDLogs();       // flush both log files (NMEA is written in whole blocks)

void getConfig();

void SDwriteLine();
void SDwrite();

#endif
