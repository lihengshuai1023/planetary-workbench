// Generalized from the user's native_geometry_query and export_primary_adjustments.
// Reads only the worker's private ISIS camera files. Pixel centres are zero based.
// Counted batches let callers send all inputs before reading the result pipe.
#include <QCoreApplication>
#include <asp/IsisIO/IsisCameraModel.h>
#include <vw/Camera/CameraModel.h>
#include <boost/shared_ptr.hpp>
#include <IException.h>
#include <cmath>
#include <iostream>
#include <sstream>
#include <iomanip>
#include <vector>
#include <string>

using Model = boost::shared_ptr<vw::camera::CameraModel>;
using V3 = vw::Vector3;
using V2 = vw::Vector2;

int main(int argc, char **argv) {
  QCoreApplication app(argc, argv);
  if(argc<2 || argc>65) return 2;
  try {
    std::vector<Model> base,adjusted;
    for(int i=1;i<argc;++i) {
      std::string name(argv[i]);
      if(name.find('/')!=std::string::npos || name.rfind("scene-",0)!=0) return 3;
      base.emplace_back(new vw::camera::IsisCameraModel(name));
    }
    std::cin.tie(nullptr);
    std::cout<<"READY"<<std::endl;
    char action;
    int count;
    double step;
    while(std::cin>>action>>count>>step) {
      if(count<1 || count>8192 || (action=='D' && !(step>0.)))return 4;
      std::ostringstream out;
      out<<std::setprecision(17);
      if(action=='W') {
        if(count!=int(base.size()) || !adjusted.empty())return 5;
        for(int i=0;i<count;++i) {
          double x,y,z;
          if(!(std::cin>>x>>y>>z) || !std::isfinite(x+y+z))return 6;
          vw::camera::AdjustedCameraModel model(base[i]);
          model.set_axis_angle_rotation(V3(0.,0.,0.));
          model.set_translation(V3(x,y,z));
          std::string name="corrected-"+std::to_string(i)+".adjust";
          model.write(name);
          auto restored=new vw::camera::AdjustedCameraModel(base[i]);
          adjusted.emplace_back(restored);
          restored->read(name);
        }
      } else {
        for(int row=0;row<count;++row) {
          int c;
          double x,y,z;
          if(!(std::cin>>c>>x>>y>>z) || c<0 || c>=int(base.size()))return 7;
          try {
            auto cam=(action=='A'||action=='B') ? adjusted.at(c) : base.at(c);
            std::ostringstream record;
            record<<std::setprecision(17);
            if(action=='R' || action=='B') {
              V2 pixel(x,y);
              V3 centre=cam->camera_center(pixel), unit=cam->pixel_to_vector(pixel);
              for(int k=0;k<3;++k) record<<centre[k]<<' ';
              record<<unit[0]<<' '<<unit[1]<<' '<<unit[2];
            } else if(action=='P'||action=='D'||action=='A') {
              V3 point(x,y,z);
              V2 image=cam->point_to_pixel(point);
              record<<image[0]<<' '<<image[1];
              if(action=='D') for(int k=0;k<3;++k) {
                V3 hi=point,lo=point;
                hi[k]+=step;lo[k]-=step;
                V2 a=cam->point_to_pixel(hi),b=cam->point_to_pixel(lo);
                V2 diff=(a-b)/(2*step);
                record<<' '<<diff[0]<<' '<<diff[1];
              }
            } else return 8;
            out<<record.str()<<'\n';
          } catch(const std::exception&) {out<<"-\n";}
        }
      }
      std::cout<<out.str()<<"."<<std::endl;
    }
    return 0;
  } catch(const Isis::IException &e) {
    std::cerr<<e.toString().toStdString()<<'\n';
  } catch(const std::exception &e) {
    std::cerr<<e.what()<<'\n';
  }
  return 1;
}
