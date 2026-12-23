// ISIS push-broom camera bridge. Adapted from the user's camera_query and
// mobile_label experiments. Input image coordinates are zero-based centres.
// "image" input: sample line 0; "ground": east longitude latitude 0.
// "xyz": Moon body-fixed metres. One output row per input; "-" means no ray.
#include <QCoreApplication>
#include "Camera.h"
#include "Cube.h"
#include "Displacement.h"
#include "IException.h"
#include "PvlGroup.h"
#include "SurfacePoint.h"
#include "Target.h"
#include "ShapeModel.h"
#include <vector>
#include "iTime.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <string>
#include <sys/stat.h>

static bool project(Isis::Camera *c, double x, double y, double z) {
  using D=Isis::Displacement;
  Isis::SurfacePoint point{D(x,D::Meters),D(y,D::Meters),D(z,D::Meters)};
  return c->SetGround(point);
}

int main(int argc,char **argv) {
  QCoreApplication app(argc,argv);
  if(argc<3) return 2;
  try {
    const std::string action(argv[2]);
    Isis::Cube cube;
    if(action=="shape"){
      // Only change a new, independent camera copy named by the worker.
      struct stat st{};
      const std::string name(argv[1]);
      if(argc!=4 || name.find('/')!=std::string::npos || name.rfind("scene-",0)!=0 ||
         lstat(argv[1],&st) || !S_ISREG(st.st_mode) || st.st_nlink!=1) return 3;
      cube.open(QString::fromUtf8(argv[1]),"rw");
      auto k=cube.group("Kernels");
      k["ShapeModel"][0]=QString::fromUtf8(argv[3]);
      cube.putGroup(k);
      cube.close();
      return 0;
    }
    const bool shifted=(action=="translated");
    if(shifted && argc!=6)return 4;
    std::array<double,3> t{};
    if(shifted)for(int i=0;i<3;++i)t[i]=std::stod(argv[3+i]);
    if(!shifted && action!="image" && action!="ground" && action!="xyz" && action!="checked_xyz" && action!="stream") return 4;
    cube.open(QString::fromUtf8(argv[1]),"r");
    auto *c=cube.camera();
    const double width=cube.sampleCount(), height=cube.lineCount();
    std::cout<<std::setprecision(17);
    double x,y,z;
    std::string mode=action;
    while(true) {
      if(action=="stream"){
        if(!(std::cin>>mode))break;
        if(mode=="flush"){std::cout<<"."<<std::endl;continue;}
      }
      if(!(std::cin>>x>>y>>z)) break;
      try {
        bool ok=((mode=="image"||shifted) ? c->SetImage(x+1,y+1) :
                 mode=="ground" ? c->SetUniversalGround(y,x) :
                 (mode=="xyz"||mode=="checked_xyz") && project(c,x,y,z));
        double s=ok?c->Sample()-1:0,l=ok?c->Line()-1:0;
        if(!ok || s<-.5 || l<-.5 || s>width-.5 || l>height-.5){
          std::cout<<"-\n";continue;
        }
        if(mode=="xyz"){
          std::cout<<s<<" "<<l<<"\n";continue;
        }
        if(mode=="checked_xyz"){
          // Independently trace this pixel through its own push-broom
          // camera to the given radius; do not substitute the DEM height
          // chosen by the camera for the projection's terrain sample.
          if(!c->SetImage(s+1,l+1)){std::cout<<"-\n";continue;}
          auto u=c->lookDirectionBodyFixed();
          double sc[3]; c->instrumentBodyFixedPosition(sc);
          const double norm=std::hypot(u[0],u[1],u[2]);
          if(!(norm>0)){std::cout<<"-\n";continue;}
          double dot=0,dist=0;
          for(int i=0;i<3;i++){
            u[i]/=norm;sc[i]*=1000.;dot+=sc[i]*u[i];dist+=sc[i]*sc[i];
          }
          const double disc=dot*dot-dist+x*x+y*y+z*z;
          if(!(disc>0 && dot<0)){std::cout<<"-\n";continue;}
          const double length=-dot-std::sqrt(disc);
          std::array<double,3> q;
          for(int i=0;i<3;i++)q[i]=sc[i]+length*u[i];
          if(!(length>0) || !project(c,q[0],q[1],q[2])){std::cout<<"-\n";continue;}
          const double miss=std::hypot(x-q[0],y-q[1],z-q[2]);
          std::cout<<s<<" "<<l<<" "<<miss<<" "<<hypot(c->Sample()-1-s,c->Line()-1-l)<<"\n";
          continue;
        }
        if(mode=="ground"&&!c->SetImage(s+1,l+1)){std::cout<<"-\n";continue;}
        double p[3],sc[3];c->Coordinate(p);c->instrumentBodyFixedPosition(sc);
        double et=c->time().Et(),lon=c->UniversalLongitude(),lat=c->UniversalLatitude();
        if(shifted){
          // For C'=C+t the observed ray keeps its direction. Re-intersect it
          // on the same ISIS shape. Never substitute the nominal footprint.
          auto look=c->lookDirectionBodyFixed();
          std::vector<double> centre(3),unit(3);
          for(int j=0;j<3;++j){
            centre[j]=sc[j]+t[j]*.001;
            unit[j]=look[j];
            sc[j]=centre[j];
          }
          auto *shape=c->target()->shape();
          if(!shape->intersectSurface(centre,unit)){std::cout<<"-\n";continue;}
          auto *hit=shape->surfaceIntersection();
          p[0]=hit->GetX().meters()*.001;
          p[1]=hit->GetY().meters()*.001;
          p[2]=hit->GetZ().meters()*.001;
          lat=std::atan2(p[2],std::hypot(p[0],p[1]))*180./M_PI;
          lon=std::atan2(p[1],p[0])*180./M_PI;
          if(lon<0)lon+=360.;
          if(!project(c,p[0]*1000.-t[0],p[1]*1000.-t[1],p[2]*1000.-t[2])){
            std::cout<<"-\n";continue;
          }
        } else if(!c->SetUniversalGround(lat,lon)){std::cout<<"-\n";continue;}
        double rt=hypot(c->Sample()-1-s,c->Line()-1-l);
        std::cout<<s<<" "<<l<<" "<<p[0]*1000<<" "<<p[1]*1000<<" "<<p[2]*1000
                 <<" "<<sc[0]*1000<<" "<<sc[1]*1000<<" "<<sc[2]*1000<<" "<<et
                 <<" "<<lon<<" "<<lat<<" "<<rt<<"\n";
      } catch(Isis::IException &){std::cout<<"-\n";}
    }
    return 0;
  } catch(Isis::IException &e) {
    std::cerr<<e.toString().toStdString()<<"\n";return 1;
  } catch(std::exception &e) {
    std::cerr<<e.what()<<"\n";return 1;
  }
}
